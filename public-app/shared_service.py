"""Test-account-only, user-scoped access to Pip's shared request outbox."""

import uuid

from shared_requests import RECIPIENTS, SharedRequestError


class SharedService:
    def __init__(self, requests, allowed_users, guard, build_draft, send, *, account_guard=None):
        users = frozenset(allowed_users)
        try:
            if not users or any(str(uuid.UUID(user)) != user for user in users):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Canonical test account IDs are required.') from None
        if not all(callable(fn) for fn in (guard, build_draft, send)):
            raise ValueError('Shared mailbox safeguards are required.')
        self.requests, self.allowed_users, self.guard = requests, users, guard
        self.build_draft, self.send = build_draft, send
        self.account_guard = account_guard

    def save_profile(self, user, profile, consent):
        if consent is not True:
            raise ValueError('Consent is required to store a matching profile.')
        if not callable(self.account_guard):
            raise SharedRequestError('Account verification is unavailable.')
        with self.requests.lock:
            with self.account_guard(user) as exists:
                if exists is not True:
                    raise SharedRequestError('Account verification is unavailable.')
                self.requests.save_profile(user, profile)

    def prepare(self, user, entry, data):
        if data.get('consent') is not True or data.get('verified') is not True:
            raise ValueError('Confirm the listing is yours and authorize Pip to send and monitor the request.')
        if not isinstance(entry, dict) or str(entry.get('broker', '')).strip().lower() not in RECIPIENTS:
            raise ValueError('Select a supported checklist entry.')
        broker = str(entry['broker']).strip().lower()
        entry_id = entry.get('id')
        draft, metadata = self.build_draft({'broker': broker, 'name': data.get('name'),
                                            'place': data.get('place', ''), 'listing': entry.get('listing_url'),
                                            'verified': True, 'authorized': True})
        draft['listing'] = metadata['listing']
        with self.requests.lock:
            with self.guard(user, entry_id) as owned:
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                request_id = self.requests.prepare(user, entry_id, broker, draft, consent=True)
        return {'id': request_id, 'draft': draft}

    def send_initial(self, user, request_id, confirmed, now):
        if confirmed is not True:
            raise ValueError('Review and confirm the request before sending.')
        self.requests.send_initial(user, request_id, guard=self.guard, send=self.send, now=now)
