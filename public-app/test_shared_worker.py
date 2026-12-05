import os
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from shared_requests import SharedRequests
from followup_monitor import OwnershipUnavailable
from shared_inbox import SharedInboxError, find_responses
from shared_transport import send_message
from shared_worker import SharedAccountCleanup, SharedListingWorker, SharedWorker, check_conversation


@contextmanager
def guard(_user, _checklist):
    yield True


class SharedWorkerTests(unittest.TestCase):
    def test_only_verified_acknowledgments_allow_a_followup(self):
        messages = lambda _: [b'header']
        self.assertEqual(check_conversation(messages, None, 'whitepages', 'id'), 'review')
        self.assertEqual(check_conversation(messages, lambda *_: True, 'whitepages', 'id'), 'verified_acknowledgment')
        self.assertEqual(check_conversation(messages, lambda *_: False, 'whitepages', 'id'), 'review')
        self.assertEqual(check_conversation(lambda _: [], None, 'whitepages', 'id'), 'none')

    def test_worker_checks_only_allowlisted_accounts_and_sends_once(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            user, other = str(uuid.uuid4()), str(uuid.uuid4())
            now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                     'subject': 'Privacy request', 'body': 'Request.'}
            ids = [requests.prepare(owner, str(uuid.uuid4()), 'whitepages', draft, consent=True)
                   for owner in (user, other)]
            for owner, request_id in zip((user, other), ids):
                requests.send_initial(owner, request_id, guard=guard, send=lambda *_: None, now=now)
            sent = []
            worker = SharedWorker(requests, [user], guard, lambda *_: 'none',
                                  lambda *args: sent.append(args), clock=lambda: now + timedelta(days=14))
            with self.assertLogs(level='WARNING'):
                result = worker.run_once()
            self.assertEqual(result, {'checked': 1, 'sent': 1, 'unavailable': 1})
            self.assertEqual(len(sent), 1)
            self.assertEqual(requests.get(user, ids[0])['state'], 'followup_sent')
            self.assertEqual(requests.get(other, ids[1])['state'], 'waiting')

    def test_cleanup_deletes_only_confirmed_missing_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            gone, present, unknown = (str(uuid.uuid4()) for _ in range(3))
            draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                     'subject': 'Privacy request', 'body': 'Request.'}
            ids = {user: requests.prepare(user, str(uuid.uuid4()), 'whitepages', draft, consent=True)
                   for user in (gone, present, unknown)}
            profile_only = str(uuid.uuid4())
            profile = {'names': ['Example Person'], 'locations': [], 'addresses': []}
            for user in (gone, present, unknown, profile_only):
                requests.save_profile(user, profile)

            class Ownership:
                @contextmanager
                def account(self, user):
                    if user == unknown:
                        raise OwnershipUnavailable()
                    yield user == present

            cleanup = SharedAccountCleanup(requests, Ownership())
            with self.assertLogs(level='WARNING'):
                self.assertEqual(cleanup.run_once(), {'unavailable': 1})
            self.assertIsNone(requests.get(gone, ids[gone]))
            self.assertIsNotNone(requests.get(present, ids[present]))
            self.assertIsNotNone(requests.get(unknown, ids[unknown]))
            self.assertIsNone(requests.get_profile(gone))
            self.assertIsNone(requests.get_profile(profile_only))
            self.assertEqual(requests.get_profile(present), profile)
            self.assertEqual(requests.get_profile(unknown), profile)

    def test_inbox_failure_or_unverified_reply_never_sends(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            user = str(uuid.uuid4())
            now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                     'subject': 'Privacy request', 'body': 'Request.'}
            request_id = requests.prepare(user, str(uuid.uuid4()), 'whitepages', draft, consent=True)
            requests.send_initial(user, request_id, guard=guard, send=lambda *_: None, now=now)

            def unavailable(_):
                raise SharedInboxError('Mailbox unavailable')

            worker = SharedWorker(requests, [user], guard,
                                  lambda broker, msg, _: check_conversation(unavailable, None, broker, msg),
                                  lambda *_: self.fail('unexpected send'),
                                  clock=lambda: now + timedelta(days=14))
            with self.assertLogs(level='WARNING'):
                self.assertEqual(worker.run_once()['unavailable'], 1)
            self.assertEqual(requests.get(user, request_id)['state'], 'waiting')
            worker.run_once()  # Reset the scan cursor.
            worker.check = lambda broker, msg, _: check_conversation(lambda _: [b'Unknown'], None, broker, msg)
            self.assertEqual(worker.run_once()['sent'], 0)
            self.assertEqual(requests.get(user, request_id)['state'], 'review')

    def test_scheduled_followup_threads_once_and_later_reply_pauses_monitoring(self):
        for broker, recipient in (('whitepages', 'privacyrequest@whitepages.com'),
                                  ('whitepages', 'support@whitepages.com'),
                                  ('spokeo', 'privacy@spokeo.com')):
            with self.subTest(broker=broker):
                self._scheduled_followup(broker, recipient)

    def _scheduled_followup(self, broker, recipient):
        class SMTP:
            sent = []
            def __init__(self, _host, _port, *, timeout, context):
                self.context = context
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def login(self, _user, _password): pass
            def send_message(self, message, *, from_addr, to_addrs):
                self.sent.append(message)
                return {}

        class IMAP:
            headers = None
            def __init__(self, _host, _port, *, ssl_context, timeout): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def login(self, _user, _password): pass
            def select(self, _folder, readonly=False):
                if not readonly:
                    raise AssertionError('Inbox must be read only')
                return 'OK', [b'1']
            def uid(self, command, *args):
                if command == 'search':
                    return 'OK', [b'1' if self.headers else b'']
                return 'OK', [(b'1 (UID 1 BODY[HEADER]', self.headers), b')']

        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            self.addCleanup(requests.close)
            user = str(uuid.uuid4())
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            now = [start]
            draft = {'from': 'pip@pryvate.me', 'to': recipient,
                     'subject': 'Privacy request', 'body': 'Synthetic request.'}
            request_id = requests.prepare(user, str(uuid.uuid4()), broker, draft, consent=True)
            send = lambda draft, message_id, reply_to: send_message(
                'synthetic-password', draft, message_id, reply_to, smtp_factory=SMTP)
            check = lambda broker, original, followup: check_conversation(
                lambda message_id: find_responses('synthetic-password', message_id,
                    related_ids=(followup,) if followup else (), client_factory=IMAP),
                None, broker, original)
            requests.send_initial(user, request_id, guard=guard, send=send, now=start)
            worker = SharedWorker(requests, [user], guard, check, send, clock=lambda: now[0])

            now[0] = start + timedelta(days=13)
            self.assertEqual(worker.run_once()['sent'], 0)
            worker.run_once()
            now[0] = start + timedelta(days=14)
            self.assertEqual(worker.run_once()['sent'], 1)
            self.assertEqual(len(SMTP.sent), 2)
            self.assertEqual(SMTP.sent[1]['In-Reply-To'], SMTP.sent[0]['Message-ID'])
            self.assertEqual(SMTP.sent[1]['References'], SMTP.sent[0]['Message-ID'])
            self.assertEqual(SMTP.sent[1]['To'], recipient)
            worker.run_once()

            IMAP.headers = f'In-Reply-To: {SMTP.sent[0]["Message-ID"]}\r\nSubject: Reply\r\n\r\n'.encode()
            now[0] += timedelta(days=1)
            self.assertEqual(worker.run_once()['sent'], 0)
            self.assertEqual(requests.get(user, request_id)['state'], 'review')
            self.assertEqual(len(SMTP.sent), 2)

    def test_worker_checks_for_replies_before_and_after_followup(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            user = str(uuid.uuid4())
            now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                     'subject': 'Privacy request', 'body': 'Request.'}
            before, after = [requests.prepare(user, str(uuid.uuid4()), 'whitepages', draft, consent=True)
                             for _ in range(2)]
            for request_id in (before, after):
                requests.send_initial(user, request_id, guard=guard, send=lambda *_: None, now=now)
            self.assertFalse(requests.send_followup(user, before, guard=guard, check=lambda *_: 'review',
                                                   send=lambda *_: self.fail('unexpected send'),
                                                   now=now + timedelta(days=1)))
            self.assertEqual(requests.get(user, before)['state'], 'review')
            self.assertTrue(requests.send_followup(user, after, guard=guard, check=lambda *_: 'none',
                                                  send=lambda *_: None, now=now + timedelta(days=14)))
            self.assertFalse(requests.send_followup(user, after, guard=guard, check=lambda *_: 'review',
                                                   send=lambda *_: self.fail('unexpected send'),
                                                   now=now + timedelta(days=15)))
            self.assertEqual(requests.get(user, after)['state'], 'review')

    def test_listing_checks_are_scheduled_as_hints_and_stop_when_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = SharedRequests(os.path.join(directory, 'shared.sqlite'), os.urandom(32))
            user = str(uuid.uuid4())
            now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com', 'subject': 'Privacy request',
                     'body': 'Request.', 'listing': 'https://whitepages.com/name/Example/Place'}
            request_id = requests.prepare(user, str(uuid.uuid4()), 'whitepages', draft, consent=True)
            requests.send_initial(user, request_id, guard=guard, send=lambda *_: None, now=now)
            current = [now + timedelta(days=2)]
            checks = []
            def check(url, broker):
                checks.append((url, broker))
                return ('gone' if len(checks) == 1 else 'live'), 'untrusted HTTP hint'
            worker = SharedListingWorker(requests, [user], guard, check, clock=lambda: current[0])
            self.assertEqual(worker.run_once()['checked'], 0)
            current[0] = now + timedelta(days=3)
            self.assertEqual(worker.run_once()['checked'], 1)
            self.assertEqual(requests.list_for_user(user)[0]['listing_hint'], 'not_found')
            worker.run_once()
            current[0] = now + timedelta(days=10)
            self.assertEqual(worker.run_once()['checked'], 1)
            self.assertEqual(requests.list_for_user(user)[0]['listing_hint'], 'page_returned')
            self.assertTrue(requests.cancel(user, request_id))
            worker.run_once()
            current[0] += timedelta(days=7)
            self.assertEqual(worker.run_once()['checked'], 0)
            self.assertEqual(len(checks), 2)


if __name__ == '__main__':
    unittest.main()
