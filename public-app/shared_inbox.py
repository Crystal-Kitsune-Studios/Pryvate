"""Bounded, read-only matching for Pip's shared mailbox.

Message headers are untrusted: a match identifies a possible conversation, not
proof that a broker sent a message or that a request has been completed.
"""

import email
import re
import imaplib
import socket
import ssl
import uuid
from email import policy
from email.parser import BytesHeaderParser
from html.parser import HTMLParser

MAIL_HOST = 'mail.crystal-kitsune-studios.com'
MAIL_USER = 'pip@pryvate.me'
MAIL_PORT = 993
MAX_MATCHES = 100
MAX_HEADER = 16384
MAX_REPLY_BYTES = 65536
MAX_REPLY_MESSAGES = 10
MAX_REPLY_TEXT = 20000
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


def _plain_html(value):
    class TextExtractor(HTMLParser):
        skipped = {'script', 'style', 'noscript'}
        blocks = {'address', 'article', 'blockquote', 'br', 'div', 'footer', 'h1', 'h2', 'h3',
                  'h4', 'header', 'li', 'ol', 'p', 'pre', 'section', 'table', 'tr', 'ul'}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []
            self.skip_depth = 0

        def handle_starttag(self, tag, _attrs):
            if tag in self.skipped:
                self.skip_depth += 1
            elif not self.skip_depth and tag in self.blocks:
                self.parts.append('\n')

        def handle_endtag(self, tag):
            if tag in self.skipped and self.skip_depth:
                self.skip_depth -= 1
            elif not self.skip_depth and tag in self.blocks:
                self.parts.append('\n')

        def handle_data(self, data):
            if not self.skip_depth:
                self.parts.append(data)

    parser = TextExtractor()
    parser.feed(value)
    parser.close()
    return ''.join(parser.parts)


def _clean_text(value):
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    value = ''.join(char for char in value if char in '\n\t' or ord(char) >= 32 and ord(char) != 127)
    value = re.sub(r'https?://[^\s<>"\']+', '[link omitted]', value, flags=re.IGNORECASE)
    return re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t]+\n', '\n', value)).strip()


def _part_text(part):
    payload = part.get_payload(decode=True)
    if payload is None:
        value = part.get_payload()
        return value if isinstance(value, str) else ''
    try:
        return payload.decode(part.get_content_charset() or 'utf-8', errors='replace')
    except LookupError:
        return payload.decode('utf-8', errors='replace')


def present_reply(raw):
    """Return bounded, inert text fields for a matched reply; never expose HTML or attachments."""
    if not isinstance(raw, bytes) or len(raw) > MAX_REPLY_BYTES + 1:
        raise SharedInboxError('Shared inbox returned an invalid reply.')
    truncated = len(raw) > MAX_REPLY_BYTES
    raw = raw[:MAX_REPLY_BYTES]
    headers = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    if headers.defects:
        raise SharedInboxError('Shared inbox returned a malformed reply header.')
    message = email.message_from_bytes(raw, policy=policy.default)
    malformed_body = bool(message.defects)
    if malformed_body:
        message = headers
    plain, rich, attachments = [], [], malformed_body

    def body_parts(part, *, root=False):
        nonlocal attachments
        if not root and (part.get_content_disposition() == 'attachment' or part.get_filename()
                         or part.get_content_maintype() == 'message'):
            attachments = True
            return
        if part.is_multipart():
            for child in part.iter_parts():
                yield from body_parts(child)
            return
        content_type = part.get_content_type()
        if content_type not in ('text/plain', 'text/html'):
            attachments = True
            return
        yield part

    if malformed_body:
        body = 'The reply body could not be displayed safely. Attachments are not shown.'
    else:
        for part in body_parts(message, root=True):
            value = _part_text(part)
            if part.get_content_type() == 'text/plain':
                plain.append(value)
            else:
                rich.append(_plain_html(value))
        body = _clean_text('\n\n'.join(plain or rich))
    if len(body) > MAX_REPLY_TEXT:
        body = body[:MAX_REPLY_TEXT].rstrip()
        truncated = True
    if not body:
        body = 'No readable text body was found. Attachments are not displayed.'
    def header(name, limit):
        value = _clean_text(str(message.get(name, '')))
        return re.sub(r'\s+', ' ', value)[:limit]
    return {
        'from': header('From', 500) or 'Unknown sender',
        'subject': header('Subject', 500) or '(no subject)',
        'date': header('Date', 100),
        'body': body,
        'truncated': truncated,
        'attachments_omitted': attachments,
    }


def find_responses(password, request_id, *, related_ids=(), include_body=False, client_factory=LocalIMAP):
    """Return bounded matching header bytes, or full bounded messages on an owner-scoped view request.

    Only call with the original ID from a server-owned, user-scoped request.
    Never expose arbitrary mailbox searches or raw results to another user.
    """
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise ValueError('A server-generated request message ID is required.')
    if not isinstance(related_ids, (tuple, list)) or len(related_ids) > 1 or any(
            not isinstance(value, str) or not REQUEST_ID.fullmatch(value) for value in related_ids):
        raise ValueError('Invalid related message IDs.')
    if not isinstance(include_body, bool):
        raise ValueError('Invalid reply view option.')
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
            if include_body and len(uids) > MAX_REPLY_MESSAGES:
                raise SharedInboxError('Shared inbox conversation is too large to display safely.')
            matches = []
            for uid in sorted(uids, key=int):
                fetch = (f'(BODY.PEEK[]<0.{MAX_REPLY_BYTES + 1}>)' if include_body else
                         '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES FROM SUBJECT)]<0.16385>)')
                status, data = client.uid('fetch', uid.decode('ascii'), fetch)
                if status != 'OK' or not isinstance(data, (list, tuple)):
                    raise SharedInboxError('Shared inbox returned incomplete message headers.')
                parts = [part for part in data if isinstance(part, tuple) and len(part) == 2
                         and isinstance(part[0], bytes)
                         and isinstance(part[1], bytes)]
                max_size = MAX_REPLY_BYTES + 1 if include_body else MAX_HEADER
                if (len(parts) != 1 or len(parts[0][1]) > max_size
                        or not re.search(rb'\bUID ' + uid + rb'\b', parts[0][0])
                        or (include_body and not re.search(rb'\r?\n\r?\n', parts[0][1]))
                        or (not include_body and not parts[0][1].endswith((b'\r\n\r\n', b'\n\n')))):
                    raise SharedInboxError('Shared inbox returned incomplete message headers.')
                raw = parts[0][1]
                if include_body:
                    separator = re.search(rb'\r?\n\r?\n', raw)
                    if not separator or separator.start() > MAX_HEADER:
                        raise SharedInboxError('Shared inbox returned incomplete message headers.')
                    raw_headers = raw[:separator.end()]
                else:
                    raw_headers = raw
                message = BytesHeaderParser(policy=policy.default).parsebytes(raw_headers)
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
