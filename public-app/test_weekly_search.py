import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'preview'))
import pipbot
from followup_monitor import OwnershipUnavailable
from shared_requests import SharedRequests
from weekly_search import WeeklySearch


class WeeklySearchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'shared.sqlite')
        self.requests = SharedRequests(self.path, os.urandom(32))
        self.addCleanup(self.requests.close)
        self.user, self.other = str(uuid.uuid4()), str(uuid.uuid4())
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.profile = {'names': ['Example Person', 'Former Person'], 'locations': ['Example City'],
                        'addresses': ['123 Private Street'], 'birthday': '1980-03-04', 'phone': '555 0100'}
        self.requests.save_profile(self.user, self.profile)
        self.calls = []
        self.exists = True

        @contextmanager
        def guard(_user):
            if self.exists is None:
                raise OwnershipUnavailable()
            yield self.exists

        self.worker = WeeklySearch(self.requests, [self.user, self.other], guard, self.search, clock=lambda: self.now)

    def search(self, user, query):
        self.calls.append((user, query))
        return [{'title': 'Possible listing', 'url': 'https://example.com/listing', 'snippet': 'Private snippet'}]

    def test_explicit_consent_snapshot_schedule_encryption_and_deletion(self):
        with self.assertRaises(ValueError):
            self.worker.enable(self.user, False, self.profile)
        with self.assertRaises(ValueError):
            self.worker.enable(self.user, True, self.profile | {'phone': 'different'})
        self.worker.enable(self.user, True, self.profile)
        self.requests.save_profile(self.user, self.profile | {'phone': 'changed'})
        self.assertEqual(self.worker.run_once()['checked'], 0)
        self.now += timedelta(days=7)
        self.assertEqual(self.worker.run_once()['checked'], 1)
        self.assertEqual(self.calls, [(self.user, 'Example Person Example City 123 Private Street 1980-03-04 555 0100')])
        self.assertEqual(self.worker.status(self.user)['status'], 'complete')
        self.assertEqual(self.worker.status(self.other), {'enabled': False, 'results': []})
        self.assertEqual(len(self.worker.status(self.user)['results']), 1)
        self.worker.run_once()
        self.assertEqual(self.worker.run_once()['checked'], 0)
        with open(self.path, 'rb') as db:
            data = db.read()
        for value in (b'Example Person', b'123 Private Street', b'Private snippet'):
            self.assertNotIn(value, data)
        self.requests.delete_profile(self.user)
        self.assertEqual(self.worker.status(self.user), {'enabled': False, 'results': []})

    def test_failure_does_not_retry_until_next_week_and_guard_fails_closed(self):
        self.worker.enable(self.user, True, self.profile)
        self.now += timedelta(days=7)
        self.exists = None
        self.assertEqual(self.worker.run_once()['unavailable'], 1)
        self.assertFalse(self.calls)
        self.worker.run_once()
        self.exists = True
        def fail(*_):
            self.calls.append('failed')
            raise pipbot.PipError('unavailable')
        self.worker.search = fail
        self.assertEqual(self.worker.run_once()['unavailable'], 1)
        self.assertEqual(self.worker.status(self.user)['status'], 'failed')
        self.worker.run_once()
        self.assertEqual(self.worker.run_once()['checked'], 0)
        self.assertEqual(self.calls, ['failed'])
        self.now += timedelta(days=7)
        self.exists = False
        self.assertEqual(self.worker.run_once()['checked'], 0)
        self.assertFalse(self.worker.status(self.user)['enabled'])

    def test_existing_weekly_results_are_classified_when_read(self):
        self.worker.enable(self.user, True, self.profile)
        self.worker.search = lambda *_: [
            {'title': 'Broker', 'url': 'https://spokeo.com/person', 'snippet': ''},
            {'title': 'Other', 'url': 'https://linkedin.com/person', 'snippet': ''},
        ]
        self.now += timedelta(days=7)
        self.worker.run_once()
        self.assertEqual([item['broker_domain'] for item in self.worker.status(self.user)['results']],
                         ['spokeo.com', None])

    def test_cancellation_waits_for_inflight_search_without_blocking_other_users(self):
        self.worker.enable(self.user, True, self.profile)
        self.now += timedelta(days=7)
        started, release, stopped = threading.Event(), threading.Event(), threading.Event()
        def search(user, query):
            started.set()
            self.assertTrue(release.wait(5))
            return self.search(user, query)
        self.worker.search = search
        running = threading.Thread(target=self.worker.run_once)
        running.start()
        self.assertTrue(started.wait(5))
        def disable():
            self.worker.disable(self.user)
            stopped.set()
        stopping = threading.Thread(target=disable)
        stopping.start()
        self.assertFalse(stopped.wait(0.1))
        self.assertFalse(self.worker.status(self.other)['enabled'])
        self.requests.save_profile(self.other, {'names': ['Other Person'], 'locations': [], 'addresses': []})
        release.set()
        running.join(5)
        stopping.join(5)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.worker.status(self.user)['enabled'])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM weekly_searches').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
