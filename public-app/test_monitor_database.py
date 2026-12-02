import unittest

from monitor_database import connection_options


class MonitorDatabaseTests(unittest.TestCase):
    def test_requires_project_bound_restricted_role_and_verified_tls(self):
        project = 'https://example.supabase.co'
        direct = connection_options('postgresql://pryvate_monitor_login:secret@db.example.supabase.co:5432/postgres',
                                    project)
        self.assertEqual(direct['sslmode'], 'verify-full')
        self.assertEqual(direct['connect_timeout'], 5)
        pooler = connection_options('postgresql://pryvate_monitor_login.example:secret@aws.pooler.supabase.com:6543/postgres',
                                    project)
        self.assertEqual(pooler['user'], 'pryvate_monitor_login.example')
        for uri in (
            'postgresql://postgres:secret@db.example.supabase.co/postgres',
            'postgresql://pryvate_monitor_login:secret@db.other.supabase.co/postgres',
            'postgresql://pryvate_monitor_login.example:secret@attacker.example/postgres',
            'postgresql://pryvate_monitor_login:secret@db.example.supabase.co/postgres?sslmode=disable',
            'postgresql://pryvate_monitor_login:secret@db.example.supabase.co/other',
        ):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                connection_options(uri, project)


if __name__ == '__main__':
    unittest.main()
