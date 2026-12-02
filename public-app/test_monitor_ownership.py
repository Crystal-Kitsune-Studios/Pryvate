import unittest
from contextlib import contextmanager

from followup_monitor import OwnershipUnavailable
from monitor_ownership import PostgresOwnership


class DatabaseError(Exception):
    pass


class FakeConnection:
    def __init__(self, value=True):
        self.value = value
        self.held = False
        self.params = None
    def __enter__(self):
        self.held = True
        return self
    def __exit__(self, *_):
        self.held = False
    @contextmanager
    def cursor(self):
        yield self
    def execute(self, query, params=None):
        if params:
            self.params = params
    def fetchone(self):
        return (self.value,)


class PostgresOwnershipTests(unittest.TestCase):
    def test_guard_holds_transaction_until_mailbox_check_finishes(self):
        connection = FakeConnection()
        guard = PostgresOwnership(lambda: connection, (DatabaseError,))
        with guard.guard('user', 'entry') as owned:
            self.assertTrue(owned)
            self.assertTrue(connection.held)
            self.assertEqual(connection.params, ('user', 'entry'))
        self.assertFalse(connection.held)

    def test_database_failure_and_invalid_results_fail_closed(self):
        for value in (None, 'unexpected'):
            guard = PostgresOwnership(lambda: FakeConnection(value), (DatabaseError,))
            with self.assertRaises(OwnershipUnavailable):
                with guard.guard('user', 'entry'):
                    self.fail('Invalid result must not allow mailbox access.')
        def fail():
            raise DatabaseError('sensitive database detail')
        guard = PostgresOwnership(fail, (DatabaseError,))
        with self.assertRaisesRegex(OwnershipUnavailable, '^Ownership verification is unavailable\\.$'):
            with guard.guard('user', 'entry'):
                self.fail('Unavailable database must not allow mailbox access.')


if __name__ == '__main__':
    unittest.main()
