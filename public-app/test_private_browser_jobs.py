import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing

from cryptography.exceptions import InvalidTag

from private_browser_jobs import PrivateBrowserJobs

USER = 'a4048df0-99a7-42e5-bb47-a9f963680c78'
OTHER = '6cc4b2e8-e3bc-42e8-90d2-8e27eadf86ee'
LISTING = 'https://www.spokeo.com/Example/City/CA/p12345678'
EMAIL = 'person@example.test'


class PrivateBrowserJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, 'jobs.sqlite')
        self.jobs = PrivateBrowserJobs(self.path, b'k' * 32)

    def tearDown(self):
        self.temp.cleanup()

    def test_owner_review_and_encrypted_storage(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        with open(self.path, 'rb') as db:
            contents = db.read()
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertNotIn(LISTING.encode(), contents)
        self.assertNotIn(EMAIL.encode(), contents)
        self.assertEqual(self.jobs.preview(USER, job['id']),
                         {**job, 'listing': LISTING, 'email': EMAIL})
        self.assertIsNone(self.jobs.preview(OTHER, job['id']))
        self.assertIsNone(self.jobs.status(OTHER, job['id']))
        self.assertIsNone(self.jobs.claim())
        self.assertFalse(self.jobs.review(OTHER, job['id'], job['revision'], True))
        self.assertFalse(self.jobs.review(USER, job['id'], 'old-revision', True))
        self.assertTrue(self.jobs.review(USER, job['id'], job['revision'], True))
        self.assertFalse(self.jobs.review(USER, job['id'], job['revision'], True))
        claimed = self.jobs.claim()
        self.assertEqual({key: claimed[key] for key in ('id', 'listing', 'email')},
                         {'id': job['id'], 'listing': LISTING, 'email': EMAIL})
        self.assertIsNone(self.jobs.claim())
        self.assertFalse(self.jobs.finish(job['id'], '0' * 64, 'awaiting_email'))
        self.assertTrue(self.jobs.finish(job['id'], claimed['lease'], 'awaiting_email'))
        self.assertFalse(self.jobs.finish(job['id'], claimed['lease'], 'awaiting_email'))
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'awaiting_email')
        with sqlite3.connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT payload FROM private_browser_jobs').fetchone()[0])

    def test_rejection_discards_data_and_never_claims(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.assertTrue(self.jobs.review(USER, job['id'], job['revision'], False))
        self.assertIsNone(self.jobs.preview(USER, job['id']))
        self.assertIsNone(self.jobs.claim())
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT state, payload FROM private_browser_jobs').fetchone(),
                             ('rejected', None))

    def test_tampering_fails_without_claiming(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.jobs.review(USER, job['id'], job['revision'], True)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE private_browser_jobs SET revision = 'tampered'")
        with self.assertRaises(InvalidTag):
            self.jobs.claim()
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'ready')

    def test_claim_is_atomic_and_interrupted_job_is_not_replayed(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.assertIsNone(self.jobs.create(USER, LISTING, EMAIL))
        self.jobs.review(USER, job['id'], job['revision'], True)
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.jobs.claim())) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result is not None for result in results), 1)
        restarted = PrivateBrowserJobs(self.path, b'k' * 32)
        self.assertIsNone(restarted.claim())
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'running')

    def test_account_cleanup_cancels_unclaimed_jobs_and_preserves_other_users(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        other = self.jobs.create(OTHER, LISTING, EMAIL)
        self.assertTrue(self.jobs.review(USER, job['id'], job['revision'], True))
        self.assertTrue(self.jobs.delete_for_user(USER))
        self.assertIsNone(self.jobs.status(USER, job['id']))
        self.assertIsNone(self.jobs.claim())
        self.assertIsNotNone(self.jobs.status(OTHER, other['id']))

    def test_account_cleanup_refuses_running_and_uncertain_jobs(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.jobs.review(USER, job['id'], job['revision'], True)
        claimed = self.jobs.claim()
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.assertEqual(self.jobs.lease_owner(job['id'], claimed['lease']), USER)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE private_browser_jobs SET state = 'uncertain' WHERE id = ?", (job['id'],))
            db.commit()
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'uncertain')

    def test_account_cleanup_after_worker_has_finished(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.jobs.review(USER, job['id'], job['revision'], True)
        claimed = self.jobs.claim()
        self.jobs.finish(job['id'], claimed['lease'], 'awaiting_email')
        self.assertTrue(self.jobs.delete_for_user(USER))
        self.assertIsNone(self.jobs.status(USER, job['id']))

    def test_account_cleanup_and_claim_are_atomic(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.jobs.review(USER, job['id'], job['revision'], True)
        gate = threading.Barrier(2)
        results = {}

        def claim():
            gate.wait()
            results['claim'] = self.jobs.claim()

        def delete():
            gate.wait()
            results['deleted'] = self.jobs.delete_for_user(USER)

        threads = [threading.Thread(target=claim), threading.Thread(target=delete)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if results['claim']:
            self.assertFalse(results['deleted'])
            self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'running')
        else:
            self.assertTrue(results['deleted'])
            self.assertIsNone(self.jobs.status(USER, job['id']))

    def test_expired_running_lease_cannot_finish(self):
        job = self.jobs.create(USER, LISTING, EMAIL)
        self.jobs.review(USER, job['id'], job['revision'], True)
        claimed = self.jobs.claim()
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE private_browser_jobs SET updated_at = 0')
        self.assertFalse(self.jobs.finish(job['id'], claimed['lease'], 'awaiting_email'))
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'uncertain')

    def test_incompatible_schema_fails_at_startup(self):
        path = os.path.join(self.temp.name, 'old.sqlite')
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE private_browser_jobs (id TEXT PRIMARY KEY, owner TEXT)')
        os.chmod(path, 0o600)
        with self.assertRaisesRegex(RuntimeError, 'Incompatible private browser database schema'):
            PrivateBrowserJobs(path, b'k' * 32)

    def test_expired_review_and_invalid_input_are_never_claimed(self):
        for listing, email in (
                ('https://example.test/Example/City/CA/p12345678', EMAIL),
                (LISTING, 'not-an-email'),
                (LISTING, 'bad\n@example.test')):
            with self.assertRaises(ValueError):
                self.jobs.create(USER, listing, email)
        job = self.jobs.create(USER, LISTING + '?tracking=private', EMAIL)
        self.assertEqual(self.jobs.preview(USER, job['id'])['listing'], LISTING)
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE private_browser_jobs SET updated_at = 0')
        self.assertFalse(self.jobs.review(USER, job['id'], job['revision'], True))
        self.assertIsNone(self.jobs.claim())
        self.assertEqual(self.jobs.status(USER, job['id'])['state'], 'failed')
        with sqlite3.connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT payload FROM private_browser_jobs').fetchone()[0])


if __name__ == '__main__':
    unittest.main()
