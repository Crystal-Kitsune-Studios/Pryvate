import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('configure_monitor_test',
                                              Path(__file__).parent / 'deploy' / 'configure-monitor-test.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SQL:
    class SQL(str):
        def format(self, value):
            return self.replace('{}', value)
    @staticmethod
    def Literal(value):
        return repr(value)


class Connection:
    def __init__(self, row):
        self.row = row
        self.queries = []
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self
    def execute(self, *args): self.queries.append(args)
    def fetchone(self): return self.row


class MonitorSetupTests(unittest.TestCase):
    def test_creates_private_monitor_configuration_without_storing_admin_password(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            connections = []
            def connect(**options):
                calls.append(options)
                connection = Connection((True, True, True) if len(calls) == 1 else (False, False, False, False))
                connections.append(connection)
                return connection
            path = setup.configure('example', 'aws.pooler.supabase.com', 'admin-password',
                                   directory, connect, SQL)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertNotIn('admin-password', path.read_text())
            self.assertEqual(calls[0]['sslmode'], 'verify-full')
            self.assertEqual(calls[1]['user'], 'pryvate_monitor_login.example')
            self.assertIn('SELECT c.oid FROM pg_catalog.pg_class', connections[1].queries[0][0])
            with self.assertRaises(FileExistsError):
                setup.configure('example', 'aws.pooler.supabase.com', 'admin-password', directory, connect, SQL)

    def test_retains_configuration_for_review_if_isolation_check_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            def connect(**options):
                calls.append(options)
                return Connection((True, True, True) if len(calls) == 1 else (False, False, True, False))
            with self.assertRaises(ValueError):
                setup.configure('example', 'aws.pooler.supabase.com', 'admin-password', directory, connect, SQL)
            self.assertTrue((Path(directory) / 'monitor-test.dsn').is_file())


if __name__ == '__main__':
    unittest.main()
