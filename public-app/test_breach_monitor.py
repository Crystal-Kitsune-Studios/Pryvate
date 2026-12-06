import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'preview'))
from breach_monitor import BreachMonitor, lookup, send_verification
from shared_requests import SharedRequestError, SharedRequests
from test_shared_transport import SMTP


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


class BreachTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SharedRequests(os.path.join(self.tmp.name, 'shared.sqlite'), os.urandom(32))
        self.addCleanup(self.store.close)
        self.user, self.other = str(uuid.uuid4()), str(uuid.uuid4())
        self.now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        self.emails, self.lookups = [], []
        self.exists = True
        @contextmanager
        def guard(_user):
            yield self.exists
        self.monitor = BreachMonitor(self.store, [self.user, self.other], guard,
                                     lambda address, code: self.emails.append((address, code)),
                                     self.search, clock=lambda: self.now)

    def search(self, address):
        self.lookups.append(address)
        return [{'name': 'Example', 'title': 'Example', 'domain': 'example.test',
                 'date': '2020-01-01', 'data_classes': ['Email addresses']}]

    def test_verification_consent_isolation_schedule_resolution_and_deletion(self):
        with self.assertRaises(ValueError):
            self.monitor.start(self.user, 'private@example.test', False)
        identifier = self.monitor.start(self.user, 'private@example.test', True)
        code = self.emails[-1][1]
        self.assertEqual(self.monitor.run_once()['checked'], 0)
        self.assertEqual(self.monitor.status(self.other), [])
        with self.assertRaises(SharedRequestError):
            self.monitor.confirm(self.other, identifier, code)
        with self.assertRaises(ValueError):
            self.monitor.confirm(self.user, identifier, '12345678' if code != '12345678' else '87654321')
        self.monitor.confirm(self.user, identifier, code)
        self.assertEqual(self.monitor.run_once()['checked'], 1)
        self.assertEqual(self.lookups, ['private@example.test'])
        self.monitor.resolve(self.user, identifier, 'Example', True)
        self.assertTrue(self.monitor.status(self.user)[0]['breaches'][0]['resolved'])
        self.monitor.run_once()
        self.assertEqual(self.monitor.run_once()['checked'], 0)
        self.now += timedelta(days=7)
        self.assertEqual(self.monitor.run_once()['checked'], 1)
        self.assertTrue(self.monitor.status(self.user)[0]['breaches'][0]['resolved'])
        with open(self.store.path, 'rb') as db:
            data = db.read()
        self.assertNotIn(b'private@example.test', data)
        self.assertNotIn(b'Email addresses', data)
        self.assertNotIn(code.encode(), data)
        with self.assertRaises(SharedRequestError):
            self.monitor.remove(self.other, identifier)
        self.monitor.remove(self.user, identifier)
        self.assertEqual(self.monitor.status(self.user), [])

    def test_expiry_retry_limits_and_missing_account(self):
        identifier = self.monitor.start(self.user, 'one@example.test', True)
        code = self.emails[-1][1]
        with self.assertRaises(ValueError):
            self.monitor.start(self.user, 'two@example.test', True)
        self.now += timedelta(minutes=16)
        with self.assertRaises(SharedRequestError):
            self.monitor.confirm(self.user, identifier, code)
        self.monitor.remove(self.user, identifier)
        identifier = self.monitor.start(self.user, 'one@example.test', True)
        self.monitor.confirm(self.user, identifier, self.emails[-1][1])
        self.exists = False
        self.assertEqual(self.monitor.run_once()['checked'], 0)
        self.assertEqual(self.monitor.status(self.user), [])
        self.assertEqual(self.lookups, [])

    def test_failed_checks_do_not_report_clean_or_retry_immediately(self):
        identifier = self.monitor.start(self.user, 'one@example.test', True)
        self.monitor.confirm(self.user, identifier, self.emails[-1][1])
        self.monitor.search = lambda _email: (_ for _ in ()).throw(SharedRequestError('unavailable'))
        self.assertEqual(self.monitor.run_once()['unavailable'], 1)
        self.assertEqual(self.monitor.status(self.user)[0]['status'], 'failed')
        self.monitor.run_once()
        self.assertEqual(self.monitor.run_once()['checked'], 0)

    def test_verification_attempts_are_limited_and_delivery_failure_is_visible(self):
        identifier = self.monitor.start(self.user, 'one@example.test', True)
        code = self.emails[-1][1]
        wrong = '12345678' if code != '12345678' else '87654321'
        for _ in range(5):
            with self.assertRaises(ValueError):
                self.monitor.confirm(self.user, identifier, wrong)
        with self.assertRaises(SharedRequestError):
            self.monitor.confirm(self.user, identifier, code)
        self.monitor.remove(self.user, identifier)
        self.now += timedelta(minutes=2)
        self.monitor.send_code = lambda *_: (_ for _ in ()).throw(OSError('delivery failure'))
        with self.assertRaises(SharedRequestError):
            self.monitor.start(self.user, 'one@example.test', True)
        self.assertEqual(self.monitor.status(self.user)[0]['status'], 'pending')

    def test_removal_waits_for_inflight_check_and_deletes_results(self):
        identifier = self.monitor.start(self.user, 'one@example.test', True)
        self.monitor.confirm(self.user, identifier, self.emails[-1][1])
        started, release, removed = threading.Event(), threading.Event(), threading.Event()
        def search(address):
            started.set()
            if not release.wait(5):
                raise SharedRequestError('Lookup timed out.')
            return self.search(address)
        self.monitor.search = search
        worker = threading.Thread(target=self.monitor.run_once)
        worker.start()
        self.assertTrue(started.wait(5))
        def remove():
            self.monitor.remove(self.user, identifier)
            removed.set()
        remover = threading.Thread(target=remove)
        remover.start()
        try:
            self.assertFalse(removed.wait(.05))
        finally:
            release.set()
            worker.join(5)
            remover.join(5)
        self.assertTrue(removed.is_set())
        self.assertEqual(self.monitor.status(self.user), [])

    def test_account_cleanup_covers_breach_only_users(self):
        self.monitor.start(self.user, 'one@example.test', True)
        self.assertIn(self.user, self.store.users_after(''))
        self.store.delete_for_user(self.user)
        self.assertEqual(self.monitor.status(self.user), [])
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM breach_verification_limits').fetchone()[0], 0)

    def test_hibp_status_and_response_validation(self):
        class Opener:
            def __init__(self, result): self.result = result
            def open(self, request, timeout):
                self.request = request
                if isinstance(self.result, Exception): raise self.result
                return Response(json.dumps(self.result).encode())
        key = '0' * 32
        opener = Opener([{'Name': 'Example', 'Title': 'Example', 'BreachDate': '2020-01-01',
                          'Domain': 'example.test', 'DataClasses': ['Email addresses']}])
        self.assertEqual(lookup(key, 'user@example.test', opener=opener)[0]['name'], 'Example')
        self.assertIn('user%40example.test', opener.request.full_url)
        self.assertEqual(lookup(key, 'user@example.test',
                                opener=Opener(HTTPError('https://example.test', 404, 'missing', {}, None))), [])
        for error in (HTTPError('https://example.test', 429, 'rate limit', {}, None), URLError('unavailable')):
            with self.assertRaises(SharedRequestError):
                lookup(key, 'user@example.test', opener=Opener(error))
        with self.assertRaises(SharedRequestError):
            lookup(key, 'user@example.test', opener=Opener([{'Name': None}]))

    def test_verification_email_uses_fixed_message_and_recipient(self):
        smtp = SMTP()
        send_verification('password', 'user@example.test', '12345678', smtp_factory=smtp)
        self.assertEqual(smtp.sent[0][1]['to_addrs'], ['user@example.test'])
        self.assertIn('12345678', smtp.sent[0][0].get_content())
        with self.assertRaises(ValueError):
            send_verification('password', 'user@example.test\nBcc: other@example.test', '12345678', smtp_factory=smtp)


if __name__ == '__main__':
    unittest.main()
