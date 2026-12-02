import importlib.util
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from mail_connect import MailConnections
from followups import FollowUps

spec = importlib.util.spec_from_file_location('configure_mail_test', Path(__file__).parent / 'deploy' / 'configure-mail-test.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class MailSetupTests(unittest.TestCase):
    def test_creates_private_test_configuration_without_exposing_secret_in_environment_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / '.config' / 'pryvate'
            state = home / '.local' / 'state' / 'pryvate'
            config.mkdir(parents=True, mode=0o700)
            state.mkdir(parents=True, mode=0o700)
            user = str(uuid.uuid4())
            setup.write_config(home, user, {'google': ('client-id', 'private-secret')})
            env_path = config / 'mail-test.env'
            env = dict(line.split('=', 1) for line in env_path.read_text().splitlines())
            self.assertNotIn('private-secret', env_path.read_text())
            for path in (env_path, config / 'mail-test.key', config / 'mail-test-google.secret'):
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual((config / 'mail-test.key').stat().st_size, 32)
            self.assertEqual(FollowUps(env['PRYVATE_FOLLOWUP_DB']).pending_after(''), [])
            with patch.dict(os.environ, env, clear=True):
                connections = MailConnections.from_environment('https://app.example')
            self.assertEqual(connections.allowed_users, {user})
            self.assertEqual(set(connections.clients), {'google'})

    def test_does_not_overwrite_existing_files_and_cleans_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / '.config' / 'pryvate'
            state = home / '.local' / 'state' / 'pryvate'
            config.mkdir(parents=True, mode=0o700)
            state.mkdir(parents=True, mode=0o700)
            secret = config / 'mail-test-google.secret'
            secret.write_text('existing')
            with self.assertRaises(FileExistsError):
                setup.write_config(home, str(uuid.uuid4()), {'google': ('client', 'new')})
            self.assertEqual(secret.read_text(), 'existing')
            self.assertFalse((config / 'mail-test.key').exists())

    def test_refuses_symlinked_private_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            actual = home / 'actual'
            actual.mkdir(mode=0o700)
            config = home / '.config' / 'pryvate'
            config.parent.mkdir()
            config.symlink_to(actual, target_is_directory=True)
            state = home / '.local' / 'state' / 'pryvate'
            state.mkdir(parents=True, mode=0o700)
            with self.assertRaises(ValueError):
                setup.write_config(home, str(uuid.uuid4()), {'google': ('client', 'secret')})
            self.assertEqual(list(actual.iterdir()), [])

    def test_existing_followup_database_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / '.config' / 'pryvate'
            state = home / '.local' / 'state' / 'pryvate'
            config.mkdir(parents=True, mode=0o700)
            state.mkdir(parents=True, mode=0o700)
            database = state / 'mail-test-followups.sqlite'
            database.write_bytes(b'existing')
            with self.assertRaises(FileExistsError):
                setup.write_config(home, str(uuid.uuid4()), {'google': ('client', 'secret')})
            self.assertEqual(database.read_bytes(), b'existing')
            self.assertEqual(list(config.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
