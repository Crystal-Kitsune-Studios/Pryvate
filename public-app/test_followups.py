import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

from followups import FollowUps


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = FollowUps(os.path.join(self.directory.name, 'followups.sqlite'))
        self.sent = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)

    def create(self, **overrides):
        values = dict(id='one', user_id='alice', checklist_id='request',
                      mailbox_id='mailbox', conversation_id='thread', mode='automatic',
                      sent_at=self.sent)
        values.update(overrides)
        return self.store.create(**values)

    def test_due_after_fourteen_days_and_one_action(self):
        self.assertEqual(self.create(), '2026-01-15T12:00:00.000000+00:00')
        self.assertFalse(self.store.claim('alice', 'one', self.sent + timedelta(days=13)))
        self.assertTrue(self.store.claim('alice', 'one', self.sent + timedelta(days=14)))
        self.assertFalse(self.store.claim('alice', 'one', self.sent + timedelta(days=15)))
        self.assertTrue(self.store.finish('alice', 'one', outcome='completed'))
        self.assertFalse(self.store.claim('alice', 'one', self.sent + timedelta(days=16)))

    def test_reply_or_cancellation_stops_pending_action(self):
        self.create()
        self.assertFalse(self.store.stop('bob', 'one', replied=True))
        self.assertTrue(self.store.stop('alice', 'one', replied=True))
        self.assertEqual(self.store.get('alice', 'one')['state'], 'replied')
        self.assertFalse(self.store.claim('alice', 'one', self.sent + timedelta(days=14)))
        self.create(id='two', checklist_id='another', mode='draft')
        self.assertTrue(self.store.stop('alice', 'two', replied=False))
        self.assertFalse(self.store.claim('alice', 'two', self.sent + timedelta(days=14)))

    def test_user_isolation_and_no_duplicate_request(self):
        self.create(mode='reminder')
        self.assertIsNone(self.store.get('bob', 'one'))
        self.assertFalse(self.store.claim('bob', 'one', self.sent + timedelta(days=14)))
        self.assertFalse(self.store.finish('bob', 'one', outcome='completed'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.create(id='duplicate')
        self.create(id='other', user_id='bob')

    def test_uncertain_delivery_is_not_retried(self):
        self.create()
        self.assertTrue(self.store.claim('alice', 'one', self.sent + timedelta(days=14)))
        self.assertTrue(self.store.finish('alice', 'one', outcome='uncertain'))
        self.assertFalse(self.store.claim('alice', 'one', self.sent + timedelta(days=15)))
        self.assertEqual(self.store.get('alice', 'one')['state'], 'uncertain')

    def test_simultaneous_claims_only_succeed_once(self):
        self.create()
        barrier = threading.Barrier(2)
        results = []
        def claim():
            barrier.wait()
            results.append(self.store.claim('alice', 'one', self.sent + timedelta(days=14)))
        workers = [threading.Thread(target=claim) for _ in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        self.assertCountEqual(results, [True, False])

    def test_invalid_inputs_are_rejected(self):
        for values in ({'mode': 'send'}, {'conversation_id': ''},
                       {'sent_at': datetime(2026, 1, 1)}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.create(**values)

    def test_database_permissions(self):
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)
        os.chmod(self.store.path, 0o644)
        with self.assertRaises(ValueError):
            FollowUps(self.store.path)


if __name__ == '__main__':
    unittest.main()
