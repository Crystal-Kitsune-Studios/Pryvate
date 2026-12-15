import base64
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.error import HTTPError

import api
from account_deletion import AccountDeletion, DeletionBusy, DeletionJournal, DeletionUncertain, SupabaseAccountAdmin
from browser_jobs import BrowserJobs
from followups import FollowUps
from mail_connect import MailConnections
from mail_vault import MailVault
from private_browser_jobs import PrivateBrowserJobs
from private_browser_takeover import Takeovers
from shared_requests import SharedRequests

USER = 'a4048df0-99a7-42e5-bb47-a9f963680c78'
OTHER = '6cc4b2e8-e3bc-42e8-90d2-8e27eadf86ee'


class AccountDeletionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = lambda name: os.path.join(self.tmp.name, name)
        self.journal = DeletionJournal(path('journal.sqlite'))
        self.shared = SharedRequests(path('shared.sqlite'), b's' * 32)
        self.addCleanup(self.shared.close)
        self.mail = MailConnections(MailVault(path('mail.sqlite'), b'm' * 32), {'microsoft': object()}, [USER, OTHER])
        self.followups = FollowUps(path('followups.sqlite'))
        self.browser = BrowserJobs(path('browser.sqlite'))
        self.private = PrivateBrowserJobs(path('private.sqlite'), b'p' * 32)
        self.quota = api.DailyQuota(path('quota.sqlite'))
        self.server = SimpleNamespace(
            weekly_search=None, breach_monitor=None, mail=self.mail, followups=self.followups,
            shared=SimpleNamespace(requests=self.shared), jobs=api.AIJobs(), browser_jobs=self.browser,
            private_browser_jobs=self.private, private_takeovers=Takeovers(), quota=self.quota, rate_lock=threading.Lock(),
            rate={(USER, 'general'): (0, 1), (OTHER, 'general'): (0, 1)},
        )
        self.deleted = []

        def delete(user):
            self.assertEqual(self.journal.pending(), [user])
            self.deleted.append(user)

        self.admin = SimpleNamespace(delete=delete)
        self.deletion = AccountDeletion(self.server, self.journal, self.admin)

    def test_removes_account_data_and_preserves_other_users(self):
        profile = {'names': ['Example'], 'locations': [], 'addresses': []}
        for user in (USER, OTHER):
            self.shared.save_profile(user, profile)
            self.mail.vault.begin(user, 'microsoft')
            self.followups.create(id=user, user_id=user, checklist_id='entry', mailbox_id='box',
                                  conversation_id='thread', mode='reminder',
                                  sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
            self.quota.allow(user)
        self.browser.create(USER)
        self.browser.create(OTHER)
        private = self.private.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        other_private = self.private.create(OTHER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'other@example.test')
        image = base64.b64encode(b'\xff\xd8\xffsynthetic').decode()
        self.server.private_takeovers.publish(private['id'], USER, image, 'challenge')
        self.server.private_takeovers.publish(other_private['id'], OTHER, image, 'challenge')
        self.deletion.delete(USER)
        self.assertEqual(self.deleted, [USER])
        self.assertEqual(self.journal.pending(), [])
        self.assertIsNone(self.shared.get_profile(USER))
        self.assertEqual(self.shared.get_profile(OTHER), profile)
        self.assertNotIn(USER, self.mail.vault.users_after(''))
        self.assertIn(OTHER, self.mail.vault.users_after(''))
        self.assertIsNone(self.followups.get(USER, USER))
        self.assertIsNotNone(self.followups.get(OTHER, OTHER))
        self.assertEqual(self.browser.list_for_user(USER), [])
        self.assertEqual(len(self.browser.list_for_user(OTHER)), 1)
        self.assertIsNone(self.private.status(USER, private['id']))
        self.assertIsNotNone(self.private.status(OTHER, other_private['id']))
        self.assertIsNone(self.server.private_takeovers.view(private['id'], USER))
        self.assertIsNotNone(self.server.private_takeovers.view(other_private['id'], OTHER))
        self.assertNotIn((USER, 'general'), self.server.rate)
        self.assertIn((OTHER, 'general'), self.server.rate)
        with closing(sqlite3.connect(self.quota.path)) as db:
            self.assertEqual(db.execute('SELECT user_id FROM usage').fetchall(), [(OTHER,)])

    def test_active_ai_or_connected_mail_stops_before_irreversible_work(self):
        self.server.jobs.jobs['job'] = {'user': USER, 'state': 'pending'}
        with self.assertRaises(DeletionBusy):
            self.deletion.delete(USER)
        self.assertEqual(self.journal.pending(), [])
        self.assertEqual(self.deleted, [])
        self.server.jobs.jobs.clear()
        state, _ = self.mail.vault.begin(USER, 'microsoft')
        self.mail.vault.save(self.mail.vault.consume(state, 'microsoft', user_id=USER),
                             {'refresh_token': 'refresh', 'address': 'user@example.test'})
        with self.assertRaises(DeletionBusy):
            self.deletion.delete(USER)
        self.assertEqual(self.journal.pending(), [])
        self.assertEqual(self.deleted, [])

    def test_active_private_worker_blocks_deletion_before_start(self):
        job = self.private.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        self.private.review(USER, job['id'], job['revision'], True)
        self.private.claim()
        with self.assertRaises(DeletionBusy):
            self.deletion.delete(USER)
        self.assertEqual(self.journal.pending(), [])
        self.assertEqual(self.deleted, [])

    def test_worker_claim_after_preflight_retains_journal_and_does_not_delete_identity(self):
        job = self.private.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        self.private.review(USER, job['id'], job['revision'], True)
        self.private.claim()
        self.private.safe_to_delete_user = lambda _user: True
        with self.assertRaises(DeletionUncertain):
            self.deletion.delete(USER)
        self.assertEqual(self.journal.pending(), [USER])
        self.assertEqual(self.deleted, [])

    def test_unknown_identity_outcome_retains_journal_and_local_data(self):
        profile = {'names': ['Example'], 'locations': [], 'addresses': []}
        self.shared.save_profile(USER, profile)

        def fail(_user):
            raise DeletionUncertain('timeout')

        self.admin.delete = fail
        with self.assertRaises(DeletionUncertain):
            self.deletion.delete(USER)
        self.assertEqual(self.journal.pending(), [USER])
        self.assertEqual(self.shared.get_profile(USER), profile)

    def test_cleanup_failure_after_identity_deletion_keeps_recovery_journal(self):
        def fail(_user):
            raise sqlite3.OperationalError('unavailable')

        self.shared.delete_for_user = fail
        with self.assertRaises(DeletionUncertain):
            self.deletion.delete(USER)
        self.assertEqual(self.deleted, [USER])
        self.assertEqual(DeletionJournal(self.journal.path).pending(), [USER])

    def test_journal_rejects_non_private_directory(self):
        directory = os.path.join(self.tmp.name, 'public')
        os.mkdir(directory, 0o755)
        os.chmod(directory, 0o755)
        with self.assertRaises(ValueError):
            DeletionJournal(os.path.join(directory, 'journal.sqlite'))

    def test_admin_delete_uses_server_credentials_and_fixed_user_path(self):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): pass

        class RecordingOpener:
            def __init__(self): self.requests = []
            def open(self, request, timeout):
                self.requests.append(request)
                if request.get_method() == 'GET':
                    raise HTTPError(request.full_url, 404, 'not found', {}, None)
                return Response()

        opener = RecordingOpener()
        SupabaseAccountAdmin('https://example.supabase.co', 'sb_secret_test', opener).delete(USER)
        request = opener.requests[0]
        self.assertEqual(request.full_url, 'https://example.supabase.co/auth/v1/admin/users/' + USER)
        self.assertEqual(request.get_method(), 'DELETE')
        self.assertEqual(request.get_header('Apikey'), 'sb_secret_test')
        self.assertEqual(request.data, b'{"should_soft_delete":false}')
        self.assertIsNone(request.get_header('Authorization'))
        SupabaseAccountAdmin('https://example.supabase.co', 'legacy-service-role', opener).delete(USER)
        self.assertEqual(opener.requests[2].get_header('Authorization'), 'Bearer legacy-service-role')

    def test_admin_delete_refuses_success_if_identity_still_exists(self):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): pass

        class Opener:
            def open(self, request, timeout): return Response()

        with self.assertRaises(DeletionUncertain):
            SupabaseAccountAdmin('https://example.supabase.co', 'sb_secret_test', Opener()).delete(USER)


if __name__ == '__main__':
    unittest.main()
