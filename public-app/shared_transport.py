"""Send shared-mailbox requests only through local, TLS-verified Mailcow submission."""

import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formatdate

from shared_inbox import MAIL_HOST, MAIL_USER, REQUEST_ID
from shared_requests import RECIPIENTS, allowed_recipient

SMTP_PORT = 465


class LocalSMTP(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        if host != MAIL_HOST or port != SMTP_PORT:
            raise OSError('Only local Mailcow is permitted.')
        sock = socket.create_connection(('127.0.0.1', port), timeout, self.source_address)
        try:
            return self.context.wrap_socket(sock, server_hostname=MAIL_HOST)
        except BaseException:
            sock.close()
            raise


def send_message(password, draft, message_id, reply_to=None, *, smtp_factory=LocalSMTP):
    if not isinstance(password, str) or not password:
        raise ValueError('Shared mailbox credentials are required.')
    if not isinstance(message_id, str) or not REQUEST_ID.fullmatch(message_id):
        raise ValueError('Invalid request message ID.')
    if reply_to is not None and (not isinstance(reply_to, str) or not REQUEST_ID.fullmatch(reply_to)):
        raise ValueError('Invalid request reference.')
    if (not isinstance(draft, dict) or draft.get('from') != MAIL_USER
            or not any(allowed_recipient(broker, draft.get('to')) for broker in RECIPIENTS)
            or not isinstance(draft.get('subject'), str) or not draft['subject']
            or len(draft['subject']) > 204 or any(ord(char) < 32 or ord(char) == 127 for char in draft['subject'])
            or not isinstance(draft.get('body'), str) or not 1 <= len(draft['body']) <= 11000):
        raise ValueError('Invalid broker message.')
    message = EmailMessage()
    message['From'] = MAIL_USER
    message['To'] = draft['to']
    message['Date'] = formatdate(localtime=True)
    message['Message-ID'] = message_id
    message['Subject'] = draft['subject']
    if reply_to:
        message['In-Reply-To'] = reply_to
        message['References'] = reply_to
    message.set_content(draft['body'])
    with smtp_factory(MAIL_HOST, SMTP_PORT, timeout=20, context=ssl.create_default_context()) as smtp:
        smtp.login(MAIL_USER, password)
        if smtp.send_message(message, from_addr=MAIL_USER, to_addrs=[draft['to']]):
            raise smtplib.SMTPException('Mailcow did not accept the recipient.')
