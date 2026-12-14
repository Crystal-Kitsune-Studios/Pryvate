import os
import tempfile
import threading
import unittest
import uuid

from mail_connect import MailConnections
from mail_oauth import OAuthError
from mail_vault import MailVault


class MailConnectionTests(unittest.TestCase):
    def test_account_wide_locks_use_a_global_order(self):
        user = next(candidate for candidate in (str(uuid.uuid4()) for _ in range(1000))
                    if hash((candidate, 'google')) % 64 > hash((candidate, 'microsoft')) % 64)
        connection = MailConnections(None, {}, [user])
        acquired = []

        class Lock:
            def __init__(self, index): self.index = index
            def __enter__(self): acquired.append(self.index)
            def __exit__(self, *args): pass

        connection.locks = [Lock(index) for index in range(64)]
        with connection.locked_user(user):
            pass
        self.assertEqual(acquired, sorted(set(acquired)))
        self.assertEqual(len(acquired), 2)

    def test_disconnect_waits_for_inflight_read_and_blocks_new_reads(self):
        user = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as directory:
            vault = MailVault(os.path.join(directory, 'mail.sqlite'), os.urandom(32))
            state, _ = vault.begin(user, 'google', now=1)
            mailbox = vault.save(vault.consume(state, 'google', now=2),
                                 {'refresh_token': 'refresh', 'address': 'user@example.test'})
            entered, release, disconnected = threading.Event(), threading.Event(), threading.Event()
            class Client:
                provider = 'google'
                def refresh(self, token):
                    return 'access', token
                def revoke(self, token):
                    return True
                def _json(self, request):
                    entered.set()
                    if not release.wait(5):
                        raise RuntimeError('Test read timed out.')
                    return {'messages': []}
            connection = MailConnections(vault, {'google': Client()}, [user])
            results, failures = [], []
            def read():
                try:
                    results.extend(connection.recent_sent(user, mailbox))
                except Exception as exc:
                    failures.append(exc)
            reader = threading.Thread(target=read)
            def disconnect():
                try:
                    connection.disconnect(user, 'google')
                except Exception as exc:
                    failures.append(exc)
                finally:
                    disconnected.set()
            reader.start()
            try:
                self.assertTrue(entered.wait(2))
                closer = threading.Thread(target=disconnect)
                closer.start()
                self.assertFalse(disconnected.wait(.1))
            finally:
                release.set()
                reader.join()
                if 'closer' in locals():
                    closer.join()
            self.assertEqual(failures, [])
            self.assertEqual(results, [])
            self.assertTrue(disconnected.is_set())
            with self.assertRaises(ValueError):
                connection.recent_sent(user, mailbox)

    def test_requires_explicit_canonical_test_user_ids(self):
        with self.assertRaises(ValueError):
            MailConnections(None, {}, [])
        with self.assertRaises(ValueError):
            MailConnections(None, {}, ['not-a-user-id'])

    def test_disconnect_removes_local_credentials_even_when_revocation_fails(self):
        user = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as directory:
            vault = MailVault(os.path.join(directory, 'mail.sqlite'), os.urandom(32))
            state, _ = vault.begin(user, 'google')
            mailbox = vault.save(vault.consume(state, 'google', user_id=user),
                                 {'refresh_token': 'refresh', 'address': 'user@example.test'})
            class Client:
                def revoke(self, token):
                    raise OAuthError('provider unavailable')
            connection = MailConnections(vault, {'google': Client()}, [user])
            self.assertFalse(connection.disconnect(user, 'google'))
            self.assertIsNone(vault.get(user, mailbox))


if __name__ == '__main__':
    unittest.main()
