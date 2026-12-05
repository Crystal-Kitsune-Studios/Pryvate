"""Conservative routing guidance; residence alone does not establish legal applicability."""

import json
from datetime import date, timedelta
from pathlib import Path

STATES = frozenset('AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO '
                   'MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC'.split())
CONFIG_PATH = Path(__file__).with_name('privacy_states.json')
POLICIES = {
    'whitepages': {'name': 'Whitepages', 'honors_all_states': False,
                   'suppression': 'https://www.whitepages.com/privacy/consumer-rights'},
    'spokeo': {'name': 'Spokeo', 'honors_all_states': False,
               'suppression': 'https://www.spokeo.com/optout'},
}


def suppression(broker):
    if broker not in POLICIES:
        raise ValueError('Unsupported broker.')
    policy = POLICIES[broker]
    return {'route': 'SUPPRESSION_FLOW', 'guidance':
            f'Use {policy["name"]}’s listing opt-out process. Review its requirements and complete it yourself.',
            'url': policy['suppression']}


def legal_email(config, state, broker):
    legal = config.get('verified_broker_legal_email', {}).get(state, {}).get(broker)
    if not legal:
        return None
    if 'template' not in legal:
        return legal
    template = config['legal_email_templates'][legal['template']]
    return {**template, **legal}


def route(state, broker, *, today=None, config_path=CONFIG_PATH):
    if not isinstance(state, str) or state not in STATES:
        raise ValueError('Select the state where you live; use its two-letter abbreviation.')
    if broker not in POLICIES:
        raise ValueError('Unsupported broker.')
    with open(config_path, encoding='utf-8') as file:
        config = json.load(file)
    verified = date.fromisoformat(config['last_verified'])
    now = today or date.today()
    policy = POLICIES[broker]
    if policy['honors_all_states']:
        return {'route': 'STANDARD_REQUEST', 'guidance': 'Review the request before sending.'}
    if state == 'CA':
        result = {'route': 'CA_DELETE_ACT', 'guidance':
                  'California residents can use the state DROP platform for participating data brokers. '
                  'This email does not submit a DROP request; coverage and exceptions vary.',
                  'url': 'https://consumer.drop.privacy.ca.gov/'}
        if verified <= now and now - verified <= timedelta(days=180):
            legal = legal_email(config, state, broker)
            if legal:
                result['legal_email'] = legal
        return result
    if verified > now or now - verified > timedelta(days=180):
        return {'route': 'APPLICABILITY_REVIEW', 'guidance':
                'The state-law reference needs updating. This request does not assert a legal right or deadline.'}
    if state in config['comprehensive'] or state in config['limited']:
        legal = legal_email(config, state, broker)
        if legal:
            return {'route': 'LEGAL_EMAIL', 'legal_email': legal, 'guidance':
                    'Review the conditional legal wording and recipient. Coverage, exceptions and '
                    'agent authorization depend on the business and the data; Whitepages may require '
                    'signed written permission and independent identity verification.'}
        return {'route': 'APPLICABILITY_REVIEW', 'guidance':
                'State-law coverage and exceptions depend on the business and the data. '
                'This request asks for assistance without asserting a legal right or deadline.'}
    if state in config['pending'] and date.fromisoformat(config['pending'][state]) <= now:
        return {'route': 'APPLICABILITY_REVIEW', 'guidance':
                'The state-law reference needs updating. This request does not assert a legal right or deadline.'}
    return suppression(broker)
