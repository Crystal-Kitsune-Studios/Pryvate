import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone

from shared_requests import SharedRequestError, SharedRequests


@contextmanager
def guard(_user, _checklist):
    yield True


class SharedRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'shared.sqlite')
        self.key = os.urandom(32)
        self.store = SharedRequests(self.path, self.key)
        self.addCleanup(self.store.close)
        self.user, self.other, self.entry = (str(uuid.uuid4()) for _ in range(3))
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                      'subject': 'Privacy request', 'body': 'Private listing for Example Person.'}

    def prepare(self):
        return self.store.prepare(self.user, self.entry, 'whitepages', self.draft, consent=True)

    def test_user_isolation_and_encrypted_request(self):
        request = self.prepare()
        self.assertIsNone(self.store.get(self.other, request))
        self.assertFalse(self.store.cancel(self.other, request))
        with closing(sqlite3.connect(self.path)) as db:
            data = db.execute('select draft from shared_requests').fetchone()[0]
        self.assertNotIn(b'Example Person', data)
        with self.assertRaises(ValueError):
            self.store.prepare(self.user, str(uuid.uuid4()), 'whitepages', self.draft, consent=False)
        with self.assertRaises(ValueError):
            self.store.prepare(self.user, str(uuid.uuid4()), 'whitepages',
                               self.draft | {'to': 'attacker@example.test'}, consent=True)

    def test_matching_profile_is_encrypted_scoped_and_deletable(self):
        profile = {'names': ['Example Person', 'Former Name'], 'locations': ['Example City'],
                   'addresses': ['123 Private Street']}
        self.store.save_profile(self.user, profile)
        self.assertEqual(self.store.get_profile(self.user), profile)
        self.assertIsNone(self.store.get_profile(self.other))
        with closing(sqlite3.connect(self.path)) as db:
            encrypted = db.execute('SELECT profile FROM matching_profiles WHERE user_id = ?', (self.user,)).fetchone()[0]
            self.assertNotIn(b'Example Person', encrypted)
            self.assertNotIn(b'123 Private Street', encrypted)
            db.execute('INSERT INTO matching_profiles VALUES (?, ?)', (self.other, encrypted))
            db.commit()
        from cryptography.exceptions import InvalidTag
        with self.assertRaises(InvalidTag):
            self.store.get_profile(self.other)
        self.store.delete_profile(self.user)
        self.assertIsNone(self.store.get_profile(self.user))

    def test_matching_profile_rejects_invalid_entries(self):
        base = {'names': ['Example Person'], 'locations': [], 'addresses': []}
        for invalid in (base | {'names': []}, base | {'addresses': ['x' * 151]},
                        base | {'locations': ['x\nother']}, base | {'names': ['x'] * 11},
                        base | {'extra': []}):
            with self.assertRaises(ValueError):
                self.store.save_profile(self.user, invalid)
        self.assertIsNone(self.store.get_profile(self.user))

    def test_followup_is_due_once_and_acknowledgment_does_not_stop_it(self):
        request = self.prepare()
        sent = []
        send = lambda *args: sent.append(args)
        self.store.send_initial(self.user, request, guard=guard, send=send, now=self.now)
        check = lambda *_: 'verified_acknowledgment'
        self.assertFalse(self.store.send_followup(self.user, request, guard=guard, check=check, send=send,
                                                 now=self.now + timedelta(days=13)))
        self.assertTrue(self.store.send_followup(self.user, request, guard=guard, check=check, send=send,
                                                now=self.now + timedelta(days=14)))
        self.assertFalse(self.store.send_followup(self.user, request, guard=guard, check=check, send=send,
                                                 now=self.now + timedelta(days=28)))
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1][2], sent[0][1])
        self.assertIn('following up', sent[1][0]['body'])
        self.assertEqual(self.store.get(self.user, request)['state'], 'followup_sent')

    def test_spokeo_followup_uses_fixed_recipient_and_thread(self):
        draft = self.draft | {'to': 'privacy@spokeo.com'}
        request = self.store.prepare(self.user, self.entry, 'spokeo', draft, consent=True)
        sent = []
        self.store.send_initial(self.user, request, guard=guard, send=lambda *args: sent.append(args), now=self.now)
        self.assertTrue(self.store.send_followup(self.user, request, guard=guard, check=lambda *_: 'none',
                                                send=lambda *args: sent.append(args), now=self.now + timedelta(days=14)))
        self.assertEqual(sent[1][0]['to'], 'privacy@spokeo.com')
        self.assertEqual(sent[1][2], sent[0][1])
        self.assertFalse(self.store.send_followup(self.user, request, guard=guard, check=lambda *_: 'none',
                                                 send=lambda *args: sent.append(args), now=self.now + timedelta(days=28)))
        self.assertEqual(len(sent), 2)

    def test_whitepages_support_recipient_is_broker_scoped_and_followed_up(self):
        draft = self.draft | {'to': 'support@whitepages.com'}
        with self.assertRaises(ValueError):
            self.store.prepare(self.user, self.entry, 'spokeo', draft, consent=True)
        with self.assertRaises(ValueError):
            self.store.prepare(self.user, self.entry, 'whitepages',
                               self.draft | {'to': 'privacy@spokeo.com'}, consent=True)
        request = self.store.prepare(self.user, self.entry, 'whitepages', draft, consent=True)
        sent = []
        self.store.send_initial(self.user, request, guard=guard, send=lambda *args: sent.append(args), now=self.now)
        self.assertTrue(self.store.send_followup(self.user, request, guard=guard, check=lambda *_: 'none',
                                                send=lambda *args: sent.append(args), now=self.now + timedelta(days=14)))
        self.assertEqual(sent[0][0]['to'], 'support@whitepages.com')
        self.assertEqual(sent[1][0]['to'], 'support@whitepages.com')

    def test_unknown_reply_pauses_and_failed_check_cannot_send(self):
        request = self.prepare()
        self.store.send_initial(self.user, request, guard=guard, send=lambda *_: None, now=self.now)
        def failed_check(*_):
            raise SharedRequestError('Inbox unavailable')
        with self.assertRaises(SharedRequestError):
            self.store.send_followup(self.user, request, guard=guard, check=failed_check,
                                     send=lambda *_: self.fail('unexpected send'), now=self.now + timedelta(days=14))
        self.assertEqual(self.store.get(self.user, request)['state'], 'waiting')
        self.assertFalse(self.store.send_followup(self.user, request, guard=guard, check=lambda *_: 'review',
                                                  send=lambda *_: self.fail('unexpected send'),
                                                  now=self.now + timedelta(days=14)))
        self.assertEqual(self.store.get(self.user, request)['state'], 'review')

    def test_uncertain_or_interrupted_send_is_never_retried(self):
        request = self.prepare()
        def failed_send(*_):
            raise OSError('private transport detail')
        with self.assertRaisesRegex(SharedRequestError, '^Delivery is uncertain'):
            self.store.send_initial(self.user, request, guard=guard, send=failed_send, now=self.now)
        with self.assertRaises(SharedRequestError):
            self.store.send_initial(self.user, request, guard=guard, send=lambda *_: None, now=self.now)
        self.assertEqual(self.store.get(self.user, request)['state'], 'uncertain')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("update shared_requests set state = 'followup_sending' where id = ?", (request,))
            db.commit()
        with self.assertRaisesRegex(SharedRequestError, 'Another process'):
            SharedRequests(self.path, self.key)
        self.store.close()
        restarted = SharedRequests(self.path, self.key)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.get(self.user, request)['state'], 'uncertain')

    def test_cancellation_waits_for_inflight_delivery(self):
        request = self.prepare()
        self.store.send_initial(self.user, request, guard=guard, send=lambda *_: None, now=self.now)
        entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
        result = []
        def send(*_):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('timed out')
        worker = threading.Thread(target=lambda: self.store.send_followup(
            self.user, request, guard=guard, check=lambda *_: 'none', send=send, now=self.now + timedelta(days=14)))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            def cancel():
                result.append(self.store.cancel(self.user, request))
                cancelled.set()
            closer = threading.Thread(target=cancel)
            closer.start()
            self.assertFalse(cancelled.wait(.1))
        finally:
            release.set()
            worker.join()
            if 'closer' in locals():
                closer.join()
        self.assertEqual(result, [True])
        self.assertEqual(self.store.get(self.user, request)['state'], 'cancelled')

    def test_removed_checklist_entry_stops_monitoring_and_sending(self):
        request = self.prepare()
        self.store.send_initial(self.user, request, guard=guard, send=lambda *_: None, now=self.now)
        @contextmanager
        def deleted(_user, _checklist):
            yield False
        self.assertFalse(self.store.send_followup(self.user, request, guard=deleted,
                                                 check=lambda *_: self.fail('unexpected mailbox check'),
                                                 send=lambda *_: self.fail('unexpected send'),
                                                 now=self.now + timedelta(days=14)))
        self.assertEqual(self.store.get(self.user, request)['state'], 'cancelled')


if __name__ == '__main__':
    unittest.main()
