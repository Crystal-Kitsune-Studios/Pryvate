import importlib.util
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('configure_shared_test', Path(__file__).parent / 'deploy' / 'configure-shared-test.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SharedSetupTests(unittest.TestCase):
    def test_creates_private_config_without_password_in_environment_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / '.config' / 'pryvate'
            state = home / '.local' / 'state' / 'pryvate'
            config.mkdir(parents=True, mode=0o700)
            state.mkdir(parents=True, mode=0o700)
            setup.write_config(home, str(uuid.uuid4()), 'secret-password')
            self.assertNotIn('secret-password', (config / 'shared-test.env').read_text())
            for path in (config / 'shared-test.env', config / 'shared-test.key', config / 'shared-test.secret',
                         state / 'shared-test.sqlite', state / 'shared-test.sqlite.lock'):
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                setup.write_config(home, str(uuid.uuid4()), 'different-password')
            self.assertEqual((config / 'shared-test.secret').read_text(), 'secret-password')

    def test_mailbox_test_sends_only_to_self_and_checks_inbox(self):
        class FakeIMAP:
            def __init__(self, *_args, **_kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *_args): pass
            def login(self, user, password): self.credentials = user, password
            def select(self, folder, readonly=False):
                self.readonly = readonly
                return 'OK', []
            def uid(self, command, *args):
                self.asserted = command, args
                return 'OK', [b'42']
        class FakeSMTP:
            def __init__(self, *_args, **_kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *_args): pass
            def login(self, user, password): self.credentials = user, password
            def send_message(self, message, from_addr, to_addrs):
                self.message, self.sender, self.recipients = message, from_addr, to_addrs
                return {}
        smtp = FakeSMTP()
        imap = FakeIMAP()
        def make_smtp(*args, **kwargs):
            self.assertEqual(args[1], 465)
            smtp.context = kwargs['context']
            return smtp
        with patch.object(setup, 'LocalIMAP', return_value=imap), patch.object(setup, 'LocalSMTP', side_effect=make_smtp):
            setup.verify_mailbox('password')
        self.assertTrue(imap.readonly)
        self.assertTrue(smtp.context.check_hostname)
        self.assertEqual((smtp.sender, smtp.recipients), ('pip@pryvate.me', ['pip@pryvate.me']))
        self.assertEqual(imap.asserted[0], 'search')
        self.assertIn(smtp.message['Message-ID'], imap.asserted[1][-1])


if __name__ == '__main__':
    unittest.main()
