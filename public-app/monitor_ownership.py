"""Hold database ownership locks for the duration of a mailbox check."""

from contextlib import contextmanager

from followup_monitor import OwnershipUnavailable


class PostgresOwnership:
    def __init__(self, connect, database_errors):
        if not callable(connect) or not database_errors:
            raise ValueError('A restricted database connection is required.')
        self.connect = connect
        self.database_errors = database_errors

    @contextmanager
    def guard(self, user_id, checklist_id):
        with self._guard('SELECT pryvate_monitor.owns_followup(%s::uuid, %s::uuid)',
                         (user_id, checklist_id)) as result:
            yield result

    @contextmanager
    def account(self, user_id):
        with self._guard('SELECT pryvate_monitor.account_exists(%s::uuid)', (user_id,)) as result:
            yield result

    @contextmanager
    def _guard(self, query, params):
        try:
            with self.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '5s'")
                    cursor.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
                    cursor.execute(query, params)
                    result = cursor.fetchone()
                    if not result or not isinstance(result[0], bool):
                        raise OwnershipUnavailable('Ownership verification returned an invalid result.')
                    yield result[0]
        except self.database_errors:
            raise OwnershipUnavailable('Ownership verification is unavailable.') from None
