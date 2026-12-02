#!/usr/bin/env python3
"""Send one self-addressed synthetic reply and verify private IMAP thread matching."""

import ssl
import sys
import time
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mail_connect import _secret_file
from shared_inbox import MAIL_HOST, MAIL_USER, find_responses, new_request_message_id
from shared_transport import LocalSMTP, SMTP_PORT


def main():
    password = _secret_file(Path.home() / '.config/pryvate/shared-test.secret').decode('utf-8')
    original, message_id = new_request_message_id(), new_request_message_id()
    message = EmailMessage()
    message['From'] = MAIL_USER
    message['To'] = MAIL_USER
    message['Subject'] = 'Pryvate private thread test'
    message['Message-ID'] = message_id
    message['In-Reply-To'] = original
    message['References'] = original
    message.set_content('This is a private synthetic reply test.')
    try:
        with LocalSMTP(MAIL_HOST, SMTP_PORT, timeout=20, context=ssl.create_default_context()) as smtp:
            smtp.login(MAIL_USER, password)
            if smtp.send_message(message, from_addr=MAIL_USER, to_addrs=[MAIL_USER]):
                raise RuntimeError('Test recipient refused.')
        for _ in range(12):
            if len(find_responses(password, original)) == 1:
                print('Shared inbox thread matching passed.')
                return
            time.sleep(5)
        raise RuntimeError('Test reply not observed.')
    except Exception:
        raise SystemExit('Thread test failed; the self-test email may have been sent. Check the inbox before retrying.') from None


if __name__ == '__main__':
    main()
