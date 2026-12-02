#!/usr/bin/env python3
"""Verify Pip's mailbox and create private test-only settings; does not enable them."""

import getpass
import imaplib
import os
import re
import smtplib
import sqlite3
import ssl
import stat
import sys
import time
import uuid
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_inbox import LocalIMAP, MAIL_HOST, MAIL_PORT, MAIL_USER, new_request_message_id
from mail_connect import _secret_file
from shared_requests import SharedRequests
from shared_transport import LocalSMTP, SMTP_PORT


class SetupError(Exception):
    pass


def write_config(home, user_id, password):
    home = Path(home)
    if any(char.isspace() for char in str(home)):
        raise ValueError('The home path must not contain whitespace.')
    try:
        if str(uuid.UUID(user_id)) != user_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('A canonical test account ID is required.') from None
    if (not isinstance(password, str) or not password or len(password) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in password)):
        raise ValueError('Invalid mailbox password.')
    config_dir = home / '.config' / 'pryvate'
    state_dir = home / '.local' / 'state' / 'pryvate'
    for path in (config_dir, state_dir):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Pryvate configuration and state directories must be private and owned by this user.')
    key_path = config_dir / 'shared-test.key'
    password_path = config_dir / 'shared-test.secret'
    database_path = state_dir / 'shared-test.sqlite'
    env_path = config_dir / 'shared-test.env'
    key = os.urandom(32)
    files = {
        key_path: key,
        password_path: password.encode('utf-8'),
        database_path: b'',
        env_path: (f'PRYVATE_SHARED_DB={database_path}\nPRYVATE_SHARED_KEY_FILE={key_path}\n'
                   f'PRYVATE_SHARED_PASSWORD_FILE={password_path}\nPRYVATE_SHARED_TEST_USERS={user_id}\n').encode(),
    }
    created = []
    try:
        for path, data in files.items():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, 'wb') as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
        store = SharedRequests(database_path, key)
        store.close()
    except (OSError, ValueError, sqlite3.Error, KeyboardInterrupt):
        for path in created:
            path.unlink()
        raise


def verify_mailbox(password):
    identifier = new_request_message_id()
    message = EmailMessage()
    message['From'] = MAIL_USER
    message['To'] = MAIL_USER
    message['Subject'] = 'Pryvate shared mailbox test'
    message['Message-ID'] = identifier
    message.set_content("This is a private test of Pip's shared mailbox.")
    print('Connecting to Pip’s inbox…', flush=True)
    with LocalIMAP(MAIL_HOST, MAIL_PORT, ssl_context=ssl.create_default_context(), timeout=20) as client:
        print('Secure inbox connection established; checking the mailbox password…', flush=True)
        try:
            client.login(MAIL_USER, password)
        except imaplib.IMAP4.error:
            raise SetupError('Mailcow rejected the Pip mailbox login. No test email was sent.') from None
        if client.select('INBOX', readonly=True)[0] != 'OK':
            raise ValueError('Could not open the shared inbox.')
        print('Inbox login passed; connecting to SMTP…', flush=True)
        with LocalSMTP(MAIL_HOST, SMTP_PORT, timeout=20, context=ssl.create_default_context()) as smtp:
            print('Secure SMTP connection established; checking the mailbox password…', flush=True)
            try:
                smtp.login(MAIL_USER, password)
            except smtplib.SMTPAuthenticationError as exc:
                raise SetupError(f'Mailcow rejected SMTP authentication (code {exc.smtp_code}). No test email was sent.') from None
            except (smtplib.SMTPException, UnicodeError):
                raise SetupError('SMTP authentication could not be completed. No test email was sent.') from None
            print('SMTP login passed; sending the self-test…', flush=True)
            if smtp.send_message(message, from_addr=MAIL_USER, to_addrs=[MAIL_USER]):
                raise ValueError('The test message was not accepted.')
        print('Mailcow accepted the self-test; waiting for it in the inbox…', flush=True)
        for _ in range(12):
            status, data = client.uid('search', None, 'HEADER', 'MESSAGE-ID', f'"{identifier}"')
            if status != 'OK' or not isinstance(data, (tuple, list)) or len(data) != 1 or not isinstance(data[0], bytes):
                raise ValueError('The inbox search was incomplete.')
            if data[0].strip():
                if not all(re.fullmatch(rb'[1-9][0-9]*', uid) for uid in data[0].split()):
                    raise ValueError('The inbox returned invalid message identifiers.')
                return
            time.sleep(5)
        raise ValueError('The test message was not observed. Check the inbox before retrying.')


def main():
    if not sys.stdin.isatty():
        raise SystemExit('Run this interactively in a private terminal.')
    existing = Path.home() / '.config' / 'pryvate' / 'mail-test.env'
    try:
        settings = dict(line.split('=', 1) for line in _secret_file(existing).decode('utf-8').splitlines() if '=' in line)
        candidate = settings.get('PRYVATE_MAIL_TEST_USERS', '')
        if str(uuid.UUID(candidate)) != candidate:
            raise ValueError()
        reuse = input('Use the existing allowlisted Pryvate test account? [y/N]: ').strip().lower() == 'y'
        user_id = candidate if reuse else input('Confirmed Pryvate test account UUID: ').strip()
    except (OSError, ValueError, UnicodeError):
        user_id = input('Confirmed Pryvate test account UUID: ').strip()
    try:
        if str(uuid.UUID(user_id)) != user_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise SystemExit('A canonical test account ID is required.') from None
    home = Path.home()
    if any(os.path.lexists(path) for path in (
            home / '.config/pryvate/shared-test.key', home / '.config/pryvate/shared-test.secret',
            home / '.config/pryvate/shared-test.env', home / '.local/state/pryvate/shared-test.sqlite')):
        raise SystemExit('Shared test files already exist; nothing was changed.')
    answer = input('Send one test email from pip@pryvate.me to itself? [y/N]: ').strip().lower()
    if answer != 'y':
        raise SystemExit('No message sent and no files changed.')
    password = getpass.getpass('Pip mailbox password (hidden): ')
    try:
        verify_mailbox(password)
        print('Mailbox test passed; creating private configuration…', flush=True)
        write_config(home, user_id, password)
    except SetupError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, imaplib.IMAP4.error, smtplib.SMTPException, ValueError, sqlite3.Error):
        raise SystemExit('Mailbox setup failed. The test email may have been sent; check the inbox before retrying.') from None
    print('Mailbox test passed and private test configuration created. It is not enabled.')


if __name__ == '__main__':
    main()
