"""Checklist for brokers that use web forms (Pip cannot email these).

Pip never submits these forms or fetches these URLs. It stores the links, shows the steps,
and reminds you to confirm removal and to recheck. Only brokers whose official opt-out page was
verified are preloaded; anything else goes through 'custom' with a URL the user supplies.
"""
from urllib.parse import urlsplit, urlunsplit
import pipbot

CUSTOM_STEPS = [
    'Find your listing on the broker’s site and copy its URL from the address bar.',
    'Open the broker’s official opt-out or privacy page (the link saved here) and follow its steps.',
    'Complete any email or phone verification it asks for.',
    'Come back here and mark it submitted.',
    'Open the listing again after a few days to confirm it is gone, then recheck every few months.',
]

BROKERS = {
    'spokeo': {
        'name': 'Spokeo', 'optout_url': 'https://www.spokeo.com/optout',
        'hosts': ('www.spokeo.com', 'spokeo.com'), 'recheck_days': 90,
        'steps': [
            'Search for yourself on spokeo.com and open your listing. Copy its URL from the address bar.',
            'Open the official opt-out page (link below), paste the listing URL, and enter an email address. '
            'You can use pip@pryvate.me so the confirmation email shows up in Pip’s inbox on this dashboard.',
            'Complete the CAPTCHA and submit. Spokeo emails you a confirmation link.',
            'Click that link, then scroll to the bottom of the opt-out page and look for the green confirmation message.',
            'Allow a few days, then open the listing URL to check it is gone. Each listing needs its own request, '
            'and listings can come back as new records arrive.',
        ],
    },
    'custom': {'name': 'Other broker', 'optout_url': None, 'hosts': None, 'recheck_days': 90, 'steps': CUSTOM_STEPS},
}


def public_brokers():
    return [{'id': k, 'name': v['name'], 'optout_url': v['optout_url'], 'steps': v['steps']} for k, v in BROKERS.items()]


def https_url(value, label, hosts=None, need_path=False):
    if not isinstance(value, str): raise pipbot.PipError(f'Enter a valid {label}.')
    value = value.strip()
    if not value or len(value) > 1500 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise pipbot.PipError(f'Enter a valid {label} without spaces.')
    try:
        p = urlsplit(value)
        if (p.scheme.lower() != 'https' or not p.hostname or p.username or p.password or p.port not in (None, 443)
                or (hosts and p.hostname.lower() not in hosts) or (need_path and len(p.path) < 2)):
            raise ValueError()
    except ValueError:
        where = f' on {hosts[0]}' if hosts else ''
        raise pipbot.PipError(f'Enter an https:// {label}{where}.') from None
    return urlunsplit(('https', p.hostname.lower(), p.path, '', ''))


def build_entry(data):
    broker_id = data.get('broker')
    broker = BROKERS.get(broker_id) if isinstance(broker_id, str) else None
    if broker is None: raise pipbot.PipError('Choose a broker from the list.')
    name, place = data.get('name'), data.get('place', '')
    if not isinstance(name, str) or not isinstance(place, str): raise pipbot.PipError('Invalid details.')
    entry = {'broker': broker_id, 'name': pipbot.clean_identity(name, 'Name', True),
             'place': pipbot.clean_identity(place, 'Location'), 'recheck_days': broker['recheck_days']}
    if broker_id == 'custom':
        bname = data.get('broker_name')
        if not isinstance(bname, str): raise pipbot.PipError('Enter the broker’s name.')
        bname = pipbot.clean_identity(bname, 'Broker name', True)
        entry.update(broker_name=bname, optout_url=https_url(data.get('optout_url'), 'official opt-out page URL'))
        raw = data.get('listing')
        entry['listing'] = https_url(raw, 'listing URL') if isinstance(raw, str) and raw.strip() else ''
    else:
        entry.update(broker_name=broker['name'], optout_url=broker['optout_url'],
                     listing=https_url(data.get('listing'), 'listing URL', hosts=broker['hosts'], need_path=True))
    return entry
