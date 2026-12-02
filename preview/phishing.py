"""Offline, heuristic email review; not a malware scanner or a verdict."""
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

MAX_EMAIL = 2_000_000
# Small, explicit examples only; absence from this list proves nothing.
BRANDS = {'mcafee': ('mcafee.com',), 'microsoft': ('microsoft.com',),
          'paypal': ('paypal.com',), 'apple': ('apple.com',)}
PHONE = re.compile(r'(?:\+?\d[\d ().-]{7,}\d)')
CALL = re.compile(r'\b(call|phone|contact|customer\s+(?:care|service|support))\b', re.I)
MONEY = re.compile(r'(?:[$€£]\s*\d|\b(?:charged|charge|order|invoice|payment|renewal|refund)\b)', re.I)
URGENT = re.compile(r'\b(immediately|urgent|within 24 hours|account (?:will be|is) (?:closed|suspended)|act now)\b', re.I)
CREDENTIALS = re.compile(r'\b(password|passcode|verification code|security code|one.time code|social security number|ssn)\b', re.I)

class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.links=[]; self.current=None
    def handle_starttag(self, tag, attrs):
        if tag.lower()=='a': self.current=[dict(attrs).get('href',''), '']
    def handle_data(self, data):
        if self.current is not None: self.current[1]+=data
    def handle_endtag(self, tag):
        if tag.lower()=='a' and self.current is not None:
            self.links.append(self.current); self.current=None

def hostname(url):
    try:
        p=urlsplit(url.strip())
        return (p.hostname or '').lower().rstrip('.') if p.scheme.lower() in ('http','https') else ''
    except (ValueError, AttributeError): return ''

def under(domain, expected):
    return domain == expected or domain.endswith('.'+expected)

def visible_parts(msg):
    # Do not traverse attached message/rfc822 or attached multipart trees.
    if msg.get_content_disposition() == 'attachment' or msg.get_filename():
        yield None
    elif msg.is_multipart():
        for child in msg.iter_parts():
            yield from visible_parts(child)
    else:
        yield msg

def analyze(raw):
    if len(raw)>MAX_EMAIL: raise ValueError('Email exceeds the 2 MB limit.')
    msg=BytesParser(policy=policy.default).parsebytes(raw)
    sender=parseaddr(str(msg.get('From','')))[1].rsplit('@',1)[-1].lower().rstrip('.')
    reply=parseaddr(str(msg.get('Reply-To','')))[1].rsplit('@',1)[-1].lower().rstrip('.')
    chunks=[str(msg.get('Subject','')), str(msg.get('From',''))]; links=[]; attachments=0
    for part in visible_parts(msg):
        if part is None:
            attachments+=1
            continue  # Never execute, extract, or inspect attachment content.
        if part.get_content_type() not in ('text/plain','text/html'): continue
        try: text=part.get_content()
        except (LookupError, UnicodeError, ValueError): continue
        if not isinstance(text,str): continue
        chunks.append(text)
        if part.get_content_type()=='text/html':
            parser=Links(); parser.feed(text); links.extend(parser.links)
    text='\n'.join(chunks); findings=[]
    def add(reason): findings.append(reason)
    if sender and reply and sender!=reply: add('Reply-To uses a different domain from From. This can be legitimate; verify independently.')
    for brand, domains in BRANDS.items():
        if re.search(r'\b'+re.escape(brand)+r'\b',text,re.I) and sender and not any(under(sender,d) for d in domains):
            add(f'The message mentions {brand.title()}, but its sender domain is not in Pip’s small {brand.title()} domain list. This is not proof of impersonation.')
    if PHONE.search(text) and CALL.search(text) and MONEY.search(text):
        add('A phone number appears alongside a call request and a charge, order, or refund. Unexpected invoices can be used in callback scams.')
    if URGENT.search(text): add('Urgency or account-pressure wording appears in the message.')
    if CREDENTIALS.search(text): add('The message mentions credentials or sensitive verification information. Never share codes in response to an unexpected request.')
    mismatch=False
    for href,label in links:
        match=re.search(r'https?://[^\s<>]+',label,re.I)
        if match:
            visible=hostname(match.group(0)); target=hostname(href)
            if visible and target and visible!=target: mismatch=True
    if mismatch: add('At least one link displays a different domain from its destination. Pip did not open it.')
    if attachments: add(f'{attachments} attachment(s) present; Pip did not inspect or open them. Treat unexpected attachments cautiously.')
    return findings

def report(raw):
    findings=analyze(raw)
    lines=['Pip’s offline email review — indicators, not a verdict.',
           'Sender addresses can be spoofed. No links were opened; attachments were not scanned.']
    if findings: lines += [f'- {f}' for f in findings]
    else: lines.append('- No listed indicators detected. This does NOT mean the message is safe.')
    lines.append('Verify unexpected requests using a trusted app, known number, or a website you navigate to independently. Report phishing to your email provider.')
    return '\n'.join(lines)
