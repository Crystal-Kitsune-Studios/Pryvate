"""Read-only view of Pip's mailbox through local Mailcow IMAP (verified TLS, loopback only)."""
import email, imaplib, re, socket, ssl
from email import policy
from email.utils import parsedate_to_datetime
import pipbot

IMAP_NAME = 'mail.crystal-kitsune-studios.com'
IMAP_PORT = 993
USER = 'pip@pryvate.me'
LIMIT = 15
BODY_MAX = 3000
CTRL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')
AUTH = re.compile(r'\b(spf|dkim|dmarc)=(\w+)', re.I)


class LocalIMAP(imaplib.IMAP4_SSL):
    """Connect to loopback only, but validate TLS against Mailcow's hostname."""
    def _create_socket(self, timeout):
        sock = socket.create_connection(('127.0.0.1', IMAP_PORT), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=IMAP_NAME)


def clean(text, limit):
    return CTRL.sub('', str(text or '').replace('\r\n', '\n').replace('\r', '\n'))[:limit]


def summarize(raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    part = msg.get_body(preferencelist=('plain',))
    if part is not None:
        try: body = part.get_content()
        except (LookupError, ValueError): body = '(Could not decode this message.)'
    elif msg.get_body(preferencelist=('html',)) is not None:
        body = '(HTML-only message. Pip shows plain text only; open it in your mail client if you trust it.)'
    else: body = '(No readable text.)'
    results = {k.lower(): v.lower() for k, v in AUTH.findall(str(msg.get('Authentication-Results', '')))}
    try: date = parsedate_to_datetime(str(msg.get('Date'))).isoformat()
    except (TypeError, ValueError): date = ''
    return {'from': clean(msg.get('From'), 200), 'subject': clean(msg.get('Subject'), 200), 'date': date,
            'auth': ' '.join(f'{k}={v}' for k, v in results.items()),
            'body': clean(body, BODY_MAX), 'attachments': len(list(msg.iter_attachments()))}


def fetch_recent(password, limit=LIMIT):
    stage = 'connect'
    try:
        with LocalIMAP(IMAP_NAME, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=20) as m:
            stage = 'auth'; m.login(USER, password)
            stage = 'read'; m.select('INBOX', readonly=True)
            typ, data = m.search(None, 'ALL')
            ids = data[0].split()[-limit:] if typ == 'OK' and data and data[0] else []
            out = []
            for i in reversed(ids):
                typ, parts = m.fetch(i, '(BODY.PEEK[])')
                if typ == 'OK' and parts and isinstance(parts[0], tuple): out.append(summarize(parts[0][1]))
            return out
    except (OSError, imaplib.IMAP4.error, ssl.SSLError):
        msg = {'connect': 'Cannot establish verified TLS to local Mailcow IMAP (port 993). Check the listener and certificate.',
               'auth': 'Mailcow rejected the Pip mailbox password.'}.get(stage, 'Could not read the mailbox.')
        raise pipbot.PipError(msg) from None
