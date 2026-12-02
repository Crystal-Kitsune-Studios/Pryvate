"""Bounded, read-only matching for Pip's shared mailbox.

Message headers are untrusted: a match identifies a possible conversation, not
proof that a broker sent a message or that a request has been completed.
"""

import email
import imaplib
import re
import socket
import ssl
import uuid
from email import policy

MAIL_HOST = 'mail.crystal-kitsune-studios.com'
MAIL_USER = 'pip@pryvate.me'
MAIL_PORT = 993
MAX_MATCHES = 100
MAX_HEADER = 16384
REQUEST_ID = re.compile(r'<[0-9a-f]{32}@pryvate\.me>')
MESSAGE_ID = re.compile(r'<[^<>\s]+>')


class SharedInboxError(Exception):
    pass


def new_request_message_id():
    return f'<{uuid.uuid4().hex}@pryvate.me>'


class LocalIMAP(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        sock = socket.create_connection(('127.0.0.1', MAIL_PORT), timeout)
        try:
            return self.ssl_context.wrap_socket(sock, server_hostname=MAIL_HOST)
        except BaseException:
            sock.close()
            raise


def _references(message):
    values = message.get_all('In-Reply-To', []) + message.get_all('References', [])
    return set(MESSAGE_ID.findall(' '.join(str(value) for value in values)))


def find_responses(password, request_id, *, related_ids=(), client_factory=LocalIMAP):
    """Return bounded matching header bytes; raise if the result may be incomplete.

    Only call with the original ID from a server-owned, user-scoped request.
    Never expose arbitrary mailbox searches or raw results to another user.
    """
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise ValueError('A server-generated request message ID is required.')
    if not isinstance(related_ids, (tuple, list)) or len(related_ids) > 1 or any(
            not isinstance(value, str) or not REQUEST_ID.fullmatch(value) for value in related_ids):
        raise ValueError('Invalid related message IDs.')
    identifiers = {request_id, *related_ids}
    if not isinstance(password, str) or not password:
        raise ValueError('Shared mailbox credentials are required.')
    try:
        with client_factory(MAIL_HOST, MAIL_PORT, ssl_context=ssl.create_default_context(), timeout=20) as client:
            client.login(MAIL_USER, password)
            status, _ = client.select('INBOX', readonly=True)
            if status != 'OK':
                raise SharedInboxError('Shared inbox is unavailable.')
            uids = set()
            for identifier in sorted(identifiers):
                for header in ('IN-REPLY-TO', 'REFERENCES'):
                    status, data = client.uid('search', None, 'HEADER', header, f'"{identifier}"')
                    if status != 'OK' or not isinstance(data, (list, tuple)) or len(data) != 1 or not isinstance(data[0], bytes):
                        raise SharedInboxError('Shared inbox search was incomplete.')
                    for uid in data[0].split():
                        if not uid.isdigit() or uid == b'0':
                            raise SharedInboxError('Shared inbox returned invalid message identifiers.')
                        uids.add(uid)
                    if len(uids) > MAX_MATCHES:
                        raise SharedInboxError('Shared inbox conversation is too large to check safely.')
            matches = []
            for uid in sorted(uids, key=int):
                status, data = client.uid(
                    'fetch', uid.decode('ascii'),
                    '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES FROM SUBJECT)]<0.16385>)',
                )
                if status != 'OK' or not isinstance(data, (list, tuple)):
                    raise SharedInboxError('Shared inbox returned incomplete message headers.')
                parts = [part for part in data if isinstance(part, tuple) and len(part) == 2
                         and isinstance(part[0], bytes)
                         and isinstance(part[1], bytes)]
                if (len(parts) != 1 or len(parts[0][1]) > MAX_HEADER
                        or not re.search(rb'\bUID ' + uid + rb'\b', parts[0][0])
                        or not parts[0][1].endswith((b'\r\n\r\n', b'\n\n'))):
                    raise SharedInboxError('Shared inbox returned incomplete message headers.')
                raw = parts[0][1]
                message = email.message_from_bytes(raw, policy=policy.default)
                if message.defects:
                    raise SharedInboxError('Shared inbox returned malformed message headers.')
                references = _references(message)
                if identifiers & references:
                    if any(REQUEST_ID.fullmatch(reference) and reference not in identifiers for reference in references):
                        raise SharedInboxError('Shared inbox message references multiple requests.')
                    matches.append(raw)
            return matches
    except (imaplib.IMAP4.error, OSError, ssl.SSLError, TimeoutError):
        raise SharedInboxError('Shared inbox is unavailable.') from None
