import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing

from cryptography.exceptions import InvalidTag

from mail_vault import MailVault


class MailVaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, 'mail.sqlite')
        self.key = os.urandom(32)
        self.vault = MailVault(self.path, self.key)
        self.alice, self.bob = str(uuid.uuid4()), str(uuid.uuid4())

    def test_oauth_state_is_single_use_expires_and_is_provider_bound(self):
        state, challenge = self.vault.begin(self.alice, 'google', now=100)
        self.assertEqual(len(challenge), 43)
        self.assertIsNone(self.vault.consume(state, 'microsoft', now=101))
        self.assertIsNone(self.vault.consume(state, 'google', user_id=self.bob, now=101))
        auth = self.vault.consume(state, 'google', now=101)
        self.assertEqual(auth['user_id'], self.alice)
        self.assertIsNone(self.vault.consume(state, 'google', now=102))
        state, _ = self.vault.begin(self.alice, 'google', now=100)
        self.assertIsNone(self.vault.consume(state, 'google', now=700))

    def test_new_authorization_and_disconnect_invalidate_prior_state(self):
        first, _ = self.vault.begin(self.alice, 'microsoft', now=1)
        second, _ = self.vault.begin(self.alice, 'microsoft', now=2)
        self.assertIsNone(self.vault.consume(first, 'microsoft', now=3))
        auth = self.vault.consume(second, 'microsoft', now=3)
        self.vault.disconnect(self.alice, 'microsoft')
        self.assertIsNone(self.vault.save(auth, {'refresh_token': 'token'}))

    def test_new_authorization_invalidates_an_in_flight_callback(self):
        state, _ = self.vault.begin(self.alice, 'google', now=1)
        auth = self.vault.consume(state, 'google', now=2)
        self.vault.begin(self.alice, 'google', now=3)
        self.assertIsNone(self.vault.save(auth, {'refresh_token': 'token'}))

    def test_credentials_are_encrypted_and_scoped_to_user_and_mailbox(self):
        state, _ = self.vault.begin(self.alice, 'google', now=1)
        auth = self.vault.consume(state, 'google', now=2)
        mailbox = self.vault.save(auth, {'refresh_token': 'private-refresh', 'email': 'private@example.test'})
        self.assertIsNone(self.vault.save(auth, {'refresh_token': 'replayed'}))
        self.assertEqual(self.vault.get(self.alice, mailbox)['credentials']['refresh_token'], 'private-refresh')
        self.assertIsNone(self.vault.get(self.bob, mailbox))
        with open(self.path, 'rb') as db:
            contents = db.read()
        self.assertNotIn(b'private-refresh', contents)
        self.assertNotIn(b'private@example.test', contents)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE mailboxes SET user_id = ? WHERE id = ?', (self.bob, mailbox))
            db.commit()
        with self.assertRaises(InvalidTag):
            self.vault.get(self.bob, mailbox)

    def test_disconnect_deletes_only_own_mailbox(self):
        ids = []
        for user in (self.alice, self.bob):
            state, _ = self.vault.begin(user, 'google', now=1)
            ids.append(self.vault.save(self.vault.consume(state, 'google', now=2),
                                       {'refresh_token': 'token'}))
        self.vault.disconnect(self.alice, 'google')
        self.assertIsNone(self.vault.get(self.alice, ids[0]))
        self.assertIsNotNone(self.vault.get(self.bob, ids[1]))

    def test_refresh_rotation_requires_current_user_and_current_token(self):
        state, _ = self.vault.begin(self.alice, 'microsoft', now=1)
        mailbox = self.vault.save(self.vault.consume(state, 'microsoft', now=2),
                                  {'refresh_token': 'old', 'address': 'user@example.test'})
        self.assertFalse(self.vault.rotate_refresh_token(self.bob, mailbox, 'old', 'new'))
        self.assertTrue(self.vault.rotate_refresh_token(self.alice, mailbox, 'old', 'new'))
        self.assertFalse(self.vault.rotate_refresh_token(self.alice, mailbox, 'old', 'later'))
        self.assertEqual(self.vault.get(self.alice, mailbox)['credentials']['refresh_token'], 'new')
        self.vault.disconnect(self.alice, 'microsoft')
        self.assertFalse(self.vault.rotate_refresh_token(self.alice, mailbox, 'new', 'later'))

    def test_requires_private_database_and_valid_key(self):
        with self.assertRaises(ValueError):
            MailVault(self.path, b'short')
        os.chmod(self.path, 0o644)
        with self.assertRaises(ValueError):
            MailVault(self.path, self.key)


if __name__ == '__main__':
    unittest.main()
