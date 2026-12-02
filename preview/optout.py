"""Single-user Whitepages request previews and authenticated local Mailcow delivery."""
import re
import secrets
import smtplib
import socket
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit, urlunsplit
import pipbot

FROM = 'pip@pryvate.me'
# Recipients are fixed in code and never taken from the request.
EMAIL_BROKERS = {
    'whitepages': {'name': 'Whitepages', 'to': 'privacyrequest@whitepages.com',
                   'hosts': ('www.whitepages.com', 'whitepages.com'), 'prefix': '/name/'},
    'spokeo': {'name': 'Spokeo', 'to': 'privacy@spokeo.com',
               'hosts': ('www.spokeo.com', 'spokeo.com'),
               'pattern': r'/[^/]+/[^/]+/[^/]+/p?[0-9]+/?'},
}
TO = EMAIL_BROKERS['whitepages']['to']
SMTP_NAME = 'mail.crystal-kitsune-studios.com'
SMTP_PORT = 587
PREVIEW_TTL = 600
SEND_GAP = 60
UNCERTAIN = 'Delivery status is uncertain. Check Mailcow logs and the recipient before trying again; no automatic retry was made.'


def clean_listing_url(url, broker):
    """Return a tracking-free HTTPS person-listing URL for this broker, or raise PipError."""
    url=url.strip()
    if len(url)>1500 or any(ord(c)<33 or ord(c)==127 for c in url):
        raise pipbot.PipError(f"Enter a valid {broker['name']} listing URL without spaces.")
    try:
        parts=urlsplit(url)
        if (parts.scheme.lower()!='https' or parts.hostname not in broker['hosts']
            or parts.username or parts.password or parts.port not in (None,443)
            or ('prefix' in broker and (not parts.path.startswith(broker['prefix']) or len(parts.path.split('/'))<4))
            or ('pattern' in broker and not re.fullmatch(broker['pattern'],parts.path))):
            raise ValueError()
    except ValueError:
        raise pipbot.PipError(f"Enter a valid HTTPS {broker['name']} person-listing URL from {broker['hosts'][0]}.") from None
    # Query parameters and fragments can contain tracking or other private data.
    return urlunsplit(('https',parts.hostname,parts.path,'',''))


def make_draft(data):
    return _build(data)[0]


def _build(data):
    if data.get('authorized') is not True or data.get('verified') is not True:
        raise pipbot.PipError('Confirm this is your information, that you verified the listing, and that you authorize Pip to contact this broker.')
    broker_id = data.get('broker', 'whitepages')
    broker = EMAIL_BROKERS.get(broker_id) if isinstance(broker_id, str) else None
    if broker is None:
        raise pipbot.PipError('That broker does not accept email requests. Use its official opt-out form.')
    name, place, url = data.get('name'), data.get('place',''), data.get('listing')
    if not all(isinstance(x,str) for x in (name,place,url)):
        raise pipbot.PipError('Invalid request details.')
    name=pipbot.clean_identity(name,'Name',True)
    place=pipbot.clean_identity(place,'Location')
    listing=clean_listing_url(url,broker)
    body=(f'Hello {broker["name"]} privacy team,\n\n'
          f'I am Pip, a privacy assistant contacting you on behalf of {name}, who has authorized this request. '
          'Please opt them out of the sale or sharing of their personal information and help remove the public listing identified below.\n\n'
          f'Name: {name}\n'+(f'City or state: {place}\n' if place else '')+f'Listing: {listing}\n\n'
          'Please confirm the next steps, including any verification or proof of authorization you require. '
          'Please reply to this email.\n\nThank you,\nPip, on behalf of '+name+'\n')
    if broker_id == 'spokeo':
        body = (f'Hello Spokeo privacy team,\n\n'
                f'I am Pip, a privacy assistant contacting you on behalf of {name}, who has authorized this request. '
                'Please help with an opt-out request for the public listing below.\n\n'
                f'Name: {name}\n'+(f'City or state: {place}\n' if place else '')+f'Listing: {listing}\n\n'
                'Please advise whether you can process this request by email or what steps and proof of authorization are required. '
                'Please reply to this email.\n\nThank you,\nPip, on behalf of '+name+'\n')
    draft={'from':FROM,'to':broker['to'],'subject':'Privacy request: opt out and remove listing','body':body}
    return draft,{'broker':broker_id,'name':name,'place':place,'listing':listing}


class LocalSMTP(smtplib.SMTP):
    """Connect to loopback only, but validate STARTTLS against Mailcow's hostname."""
    def _get_socket(self, host, port, timeout):
        if host != SMTP_NAME or port != SMTP_PORT:
            raise OSError('Only local Mailcow is permitted.')
        return socket.create_connection(('127.0.0.1',port), timeout, self.source_address)


def deliver(draft,password):
    msg=EmailMessage()
    msg['From']=FROM
    msg['To']=draft['to']
    msg['Date']=formatdate(localtime=True)
    msg['Message-ID']=make_msgid(domain='pryvate.me')
    msg['Subject']=draft['subject']
    msg.set_content(draft['body'])
    stage='connect'
    try:
        with LocalSMTP(SMTP_NAME,SMTP_PORT,timeout=20) as smtp:
            smtp.ehlo_or_helo_if_needed()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            stage='auth'
            smtp.login(FROM,password)
            stage='send'
            refused=smtp.send_message(msg,from_addr=FROM,to_addrs=[draft['to']])
            if refused:
                return 'Mailcow did not accept the recipient. Check the Mailcow logs before trying again.'
        return None
    except (OSError, smtplib.SMTPException, ssl.SSLError):
        if stage=='send':
            return UNCERTAIN
        if stage=='auth':
            return 'Mailcow authentication failed. Confirm the Pip mailbox password and Mailcow SMTP settings; no message was sent.'
        return 'Cannot establish verified TLS to local Mailcow. Check the local SMTP listener and certificate; no message was sent.'


class Requests:
    def __init__(self,password=None,ledger=None):
        self.password=password
        self.ledger=ledger
        self.lock=threading.Lock()
        self.pending=None
        self.last_attempt=None

    def prepare(self,data):
        draft,meta=_build(data)
        with self.lock:
            token=secrets.token_urlsafe(32)
            self.pending={'token':token,'draft':draft,'meta':meta,'time':time.monotonic()}
        return {**draft,'token':token,'enabled':bool(self.password)}

    def send(self,data):
        if not self.password: raise pipbot.PipError('Sending is disabled. Restart with --mailcow-mail to enable it.')
        token=data.get('token')
        if data.get('confirm') is not True or not isinstance(token,str):
            raise pipbot.PipError('Review the request and confirm before sending.')
        with self.lock:
            p=self.pending
            if not p or not secrets.compare_digest(token,p['token']) or time.monotonic()-p['time']>PREVIEW_TTL:
                self.pending=None
                raise pipbot.PipError('Preview expired or was already used. Prepare a new preview.')
            if self.last_attempt is not None and time.monotonic()-self.last_attempt<SEND_GAP:
                raise pipbot.PipError('Please wait one minute between sending attempts.')
            self.pending=None
            self.last_attempt=time.monotonic()
        error=deliver(p['draft'],self.password)
        # A request that may have gone out is recorded so it can be rechecked; failures before send are not.
        if self.ledger is not None and (error is None or error==UNCERTAIN):
            try: self.ledger.add(p['meta'],'sent' if error is None else 'uncertain')
            except Exception: pass
        if error: raise pipbot.PipError(error)
        return {'message':'Mailcow accepted the request for delivery. This does not confirm delivery or removal. Check Pip’s mailbox for replies.'}
