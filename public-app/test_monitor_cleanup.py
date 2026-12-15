import os
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from followup_monitor import OwnershipUnavailable
from followups import FollowUps
from mail_connect import MailConnections
from mail_vault import MailVault
from monitor_cleanup import AccountCleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.vault = MailVault(os.path.join(self.directory.name, 'mail.sqlite'), os.urandom(32))
        self.followups = FollowUps(os.path.join(self.directory.name, 'followups.sqlite'))
        self.deleted = str(uuid.uuid4())
        self.active = str(uuid.uuid4())
        self.boxes = {}
        for user in (self.deleted, self.active):
            state, _ = self.vault.begin(user, 'microsoft')
            self.boxes[user] = self.vault.save(self.vault.consume(state, 'microsoft', user_id=user),
                                                {'refresh_token': 'refresh', 'address': 'user@example.test'})
            self.followups.create(id=user, user_id=user, checklist_id='entry', mailbox_id=self.boxes[user],
                                  conversation_id='thread', mode='reminder', sent_message_id='sent',
                                  sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.mail = MailConnections(self.vault, {'microsoft': object()}, [self.active])

    def test_only_confirmed_deleted_accounts_are_purged(self):
        deleted = self.deleted
        class Ownership:
            @contextmanager
            def account(self, user):
                yield user != deleted
        cleanup = AccountCleanup(self.mail, self.followups, Ownership())
        self.assertEqual(cleanup.run_once()['unavailable'], 0)
        self.assertIsNone(self.vault.get(self.deleted, self.boxes[self.deleted]))
        self.assertIsNone(self.followups.get(self.deleted, self.deleted))
        self.assertNotIn(self.deleted, self.vault.users_after(''))
        self.assertIsNotNone(self.vault.get(self.active, self.boxes[self.active]))
        self.assertIsNotNone(self.followups.get(self.active, self.active))

    def test_database_failure_does_not_remove_local_data(self):
        class Ownership:
            @contextmanager
            def account(self, user):
                raise OwnershipUnavailable('offline')
                yield
        with self.assertLogs(level='WARNING'):
            result = AccountCleanup(self.mail, self.followups, Ownership()).run_once()
        self.assertEqual(result['unavailable'], 2)
        for user in (self.deleted, self.active):
            self.assertIsNotNone(self.vault.get(user, self.boxes[user]))
            self.assertIsNotNone(self.followups.get(user, user))

    def test_followups_are_cleaned_when_mailbox_data_is_already_gone(self):
        self.vault.delete_user(self.deleted)
        deleted = self.deleted

        class Ownership:
            @contextmanager
            def account(self, user):
                yield user != deleted

        self.assertEqual(AccountCleanup(self.mail, self.followups, Ownership()).run_once()['unavailable'], 0)
        self.assertIsNone(self.followups.get(self.deleted, self.deleted))
        self.assertIsNotNone(self.followups.get(self.active, self.active))

    def test_followups_without_mailbox_are_retained_if_ownership_is_unavailable(self):
        self.vault.delete_user(self.deleted)

        class Ownership:
            @contextmanager
            def account(self, user):
                raise OwnershipUnavailable('offline')
                yield

        with self.assertLogs(level='WARNING'):
            result = AccountCleanup(self.mail, self.followups, Ownership()).run_once()
        self.assertEqual(result['unavailable'], 2)
        self.assertIsNotNone(self.followups.get(self.deleted, self.deleted))

    def test_cleanup_pages_across_both_stores_without_skipping_users(self):
        users = [str(uuid.uuid4()) for _ in range(101)]
        for user in users:
            self.followups.create(id=user, user_id=user, checklist_id='entry', mailbox_id='missing',
                                  conversation_id='thread', mode='reminder',
                                  sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        active = self.active

        class Ownership:
            @contextmanager
            def account(self, user):
                yield user == active

        cleanup = AccountCleanup(self.mail, self.followups, Ownership())
        self.assertEqual(cleanup.run_once()['unavailable'], 0)
        self.assertEqual(cleanup.run_once()['unavailable'], 0)
        for user in users:
            self.assertIsNone(self.followups.get(user, user))
        self.assertIsNotNone(self.followups.get(active, active))


if __name__ == '__main__':
    unittest.main()
