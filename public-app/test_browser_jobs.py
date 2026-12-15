import os
import sqlite3
import tempfile
import unittest
from contextlib import closing

from browser_jobs import BrowserJobs

USER = 'a4048df0-99a7-42e5-bb47-a9f963680c78'
OTHER_USER = '6cc4b2e8-e3bc-42e8-90d2-8e27eadf86ee'


class BrowserJobTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.jobs = BrowserJobs(os.path.join(self.tempdir.name, 'jobs.sqlite'))

    def tearDown(self):
        self.tempdir.cleanup()

    def test_owner_review_gates_mock_completion(self):
        created = self.jobs.create(USER)
        job_id = created['id']
        self.assertEqual(self.jobs.claim(), {'id': job_id})
        self.assertIsNone(self.jobs.claim())
        self.assertTrue(self.jobs.await_review(job_id))
        self.assertFalse(self.jobs.review(OTHER_USER, job_id, True))
        self.assertEqual(self.jobs.decision(job_id), 'pending')
        self.assertTrue(self.jobs.review(USER, job_id, True))
        self.assertFalse(self.jobs.review(USER, job_id, False))
        self.assertEqual(self.jobs.decision(job_id), 'approved')
        self.assertTrue(self.jobs.finish(job_id, True))
        self.assertEqual(self.jobs.list_for_user(USER)[0]['state'], 'completed')
        self.assertEqual(self.jobs.list_for_user(USER)[0]['outcome'], 'mock_request_received')
        self.assertEqual(self.jobs.list_for_user(OTHER_USER), [])

    def test_rejection_never_completes_as_submitted(self):
        job_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        self.jobs.await_review(job_id)
        self.assertTrue(self.jobs.review(USER, job_id, False))
        self.assertEqual(self.jobs.decision(job_id), 'rejected')
        self.assertTrue(self.jobs.finish(job_id, True))
        job = self.jobs.list_for_user(USER)[0]
        self.assertEqual((job['state'], job['outcome']), ('rejected', 'not_submitted'))

    def test_limits_each_user_to_one_active_job(self):
        self.jobs.create(USER)
        self.assertIsNone(self.jobs.create(USER))
        self.assertIsNotNone(self.jobs.create(OTHER_USER))

    def test_account_cleanup_removes_queued_jobs_only_for_owner(self):
        self.jobs.create(USER)
        other = self.jobs.create(OTHER_USER)
        self.assertTrue(self.jobs.delete_for_user(USER))
        self.assertEqual(self.jobs.list_for_user(USER), [])
        self.assertEqual(self.jobs.claim(), {'id': other['id']})

    def test_account_cleanup_waits_for_running_mock_worker(self):
        job_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.jobs.await_review(job_id)
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.jobs.review(USER, job_id, True)
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.jobs.finish(job_id, True)
        self.assertTrue(self.jobs.delete_for_user(USER))
        self.assertEqual(self.jobs.list_for_user(USER), [])

    def test_account_cleanup_does_not_assume_worker_stopped_after_rejection_or_timeout(self):
        job_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        self.jobs.await_review(job_id)
        self.jobs.review(USER, job_id, False)
        self.assertFalse(self.jobs.delete_for_user(USER))
        self.jobs.finish(job_id, True)
        self.assertTrue(self.jobs.delete_for_user(USER))

        self.jobs.create(USER)
        self.jobs.claim()
        with closing(sqlite3.connect(self.jobs.path)) as db:
            db.execute('UPDATE browser_jobs SET updated_at = 0')
            db.commit()
        self.assertIsNone(self.jobs.claim())
        self.assertFalse(self.jobs.delete_for_user(USER))

    def test_only_owner_can_dismiss_terminal_jobs(self):
        job_id = self.jobs.create(USER)['id']
        self.assertFalse(self.jobs.dismiss(USER, job_id))
        self.jobs.claim()
        self.jobs.await_review(job_id)
        self.assertFalse(self.jobs.dismiss(USER, job_id))
        self.assertTrue(self.jobs.review(USER, job_id, False))
        self.assertTrue(self.jobs.finish(job_id, True))
        self.assertFalse(self.jobs.dismiss(OTHER_USER, job_id))
        self.assertTrue(self.jobs.dismiss(USER, job_id))
        self.assertEqual(self.jobs.list_for_user(USER), [])

        completed_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        self.jobs.await_review(completed_id)
        self.jobs.review(USER, completed_id, True)
        self.jobs.finish(completed_id, True)
        self.assertTrue(self.jobs.dismiss(USER, completed_id))

        failed_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        self.jobs.await_review(failed_id)
        self.jobs.review(USER, failed_id, True)
        self.jobs.finish(failed_id, False)
        self.assertTrue(self.jobs.dismiss(USER, failed_id))

    def test_stale_running_job_fails_instead_of_being_replayed(self):
        job_id = self.jobs.create(USER)['id']
        self.jobs.claim()
        with sqlite3.connect(self.jobs.path) as db:
            db.execute('UPDATE browser_jobs SET updated_at = 0 WHERE id = ?', (job_id,))
        self.assertIsNone(self.jobs.claim())
        job = self.jobs.list_for_user(USER)[0]
        self.assertEqual((job['state'], job['outcome']), ('failed', 'mock_run_failed'))


if __name__ == '__main__':
    unittest.main()
