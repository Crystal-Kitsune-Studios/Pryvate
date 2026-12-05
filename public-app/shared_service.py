"""Test-account-only, user-scoped access to Pip's shared request outbox."""

import uuid

import privacy_routing
from shared_inbox import MAX_REPLY_MESSAGES, SharedInboxError, present_reply
from shared_requests import RECIPIENTS, SharedRequestError


class SharedService:
    def __init__(self, requests, allowed_users, guard, build_draft, send, *,
                 account_guard=None, fetch_replies=None):
        users = frozenset(allowed_users)
        try:
            if not users or any(str(uuid.UUID(user)) != user for user in users):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Canonical test account IDs are required.') from None
        if not all(callable(fn) for fn in (guard, build_draft, send)):
            raise ValueError('Shared mailbox safeguards are required.')
        if fetch_replies is not None and not callable(fetch_replies):
            raise ValueError('Shared reply retrieval must be callable.')
        self.requests, self.allowed_users, self.guard = requests, users, guard
        self.build_draft, self.send = build_draft, send
        self.account_guard = account_guard
        self.fetch_replies = fetch_replies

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
        routing = privacy_routing.route(data.get('state'), broker)
        with self.requests.lock:
            with self.guard(user, entry_id) as owned:
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                if self.requests.has_state_rejection(user, broker, data['state']):
                    routing = privacy_routing.suppression(broker)
                    routing['guidance'] = ('You recorded a state-based rejection for this broker. '
                                           + routing['guidance'])
                if routing['route'] == 'SUPPRESSION_FLOW':
                    return {'routing': routing}
                draft, metadata = self.build_draft({'broker': broker, 'name': data.get('name'),
                                                    'place': data.get('place', ''), 'listing': entry.get('listing_url'),
                                                    'verified': True, 'authorized': True})
                legal = routing.get('legal_email')
                if legal:
                    body, marker, closing = draft['body'].rpartition('\n\nThank you,\n')
                    if not marker:
                        raise SharedRequestError('The request draft could not be prepared safely.')
                    residence = legal.get('state_name') if data['state'] != 'CA' else 'California'
                    if not residence:
                        raise SharedRequestError('The legal reference is incomplete.')
                    draft['body'] = (f"{body}\n\nThe person I represent resides in {residence}. Regarding the "
                                     f"{legal['law']}: {legal['request']} {legal['deadline']}{marker}{closing}")
                    if 'recipient' in legal:
                        draft['to'] = legal['recipient']
                    draft['legal_routing'] = legal
                draft['listing'] = metadata['listing']
                draft['routing_state'] = data['state']
                request_id = self.requests.prepare(user, entry_id, broker, draft, consent=True)
        return {'id': request_id, 'draft': draft, 'routing': routing}

    def record_state_rejection(self, user, request_id, confirmed, state=None):
        if confirmed is not True:
            raise ValueError('Review the reply and confirm the state-based rejection.')
        if state is not None and (not isinstance(state, str) or state not in privacy_routing.STATES):
            raise ValueError('Enter the two-letter state where you lived when this request was made.')
        with self.requests.lock:
            self.replies(user, request_id)
            context = self.requests.reply_context(user, request_id)
            if not context:
                raise SharedRequestError('No reply is awaiting review.')
            with self.guard(user, context['checklist_id']) as owned:
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                request = self.requests.get(user, request_id)
                self.requests.record_state_rejection(user, request_id, state)
        routing = privacy_routing.suppression(request['broker'])
        routing['guidance'] = 'State-based rejection recorded. ' + routing['guidance']
        return routing

    def send_initial(self, user, request_id, confirmed, now):
        if confirmed is not True:
            raise ValueError('Review and confirm the request before sending.')
        with self.requests.lock:
            draft = self.requests.preview(user, request_id)
            legal = draft.get('legal_routing')
            if not legal and 'The person I represent resides in ' in draft['body']:
                raise SharedRequestError('The legal reference cannot be verified. Do not send this draft; contact privacy@pryvate.me.')
            if legal:
                request = self.requests.get(user, request_id)
                routing = privacy_routing.route(draft.get('routing_state'), request['broker'])
                if routing.get('legal_email') != legal:
                    raise SharedRequestError('The legal reference changed or expired. Do not send this draft; contact privacy@pryvate.me.')
            self.requests.send_initial(user, request_id, guard=self.guard, send=self.send, now=now)

    def replies(self, user, request_id):
        if not callable(self.fetch_replies):
            raise SharedRequestError('Reply viewing is unavailable.')
        context = self.requests.reply_context(user, request_id)
        if not context:
            raise SharedRequestError('No reply is awaiting review.')
        with self.guard(user, context['checklist_id']) as owned:
            if owned is not True:
                raise SharedRequestError('Account or checklist ownership is unavailable.')
            try:
                raw_replies = self.fetch_replies(
                    context['message_id'],
                    related_ids=(context['followup_message_id'],) if context['followup_message_id'] else (),
                )
            except SharedInboxError:
                raise SharedRequestError('The reply is temporarily unavailable. Try again later.') from None
        if not isinstance(raw_replies, list) or not raw_replies:
            raise SharedRequestError('No matching reply is currently available.')
        if len(raw_replies) > MAX_REPLY_MESSAGES:
            raise SharedRequestError('Too many replies are available to display safely.')
        try:
            return [present_reply(reply) for reply in raw_replies]
        except SharedInboxError:
            raise SharedRequestError('The reply could not be displayed safely.') from None
