"""Restricted, fail-closed account deletion for a single API instance."""

import os
import sqlite3
import stat
from contextlib import ExitStack, closing
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from cryptography.exceptions import InvalidTag

import pipbot


class DeletionBusy(Exception):
    pass


class DeletionUncertain(Exception):
    pass


class DeletionJournal:
    def __init__(self, path):
        self.path = str(path)
        directory = os.stat(os.path.dirname(os.path.abspath(self.path)), follow_symlinks=False)
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            raise ValueError('Deletion journal directory must be private and owned by the service user.')
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('Deletion journal must be a private regular file.')
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS pending_deletions '
                       '(user_id TEXT PRIMARY KEY NOT NULL)')
            db.commit()

    def pending(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute('SELECT user_id FROM pending_deletions')]

    def begin(self, user):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('INSERT INTO pending_deletions (user_id) VALUES (?)', (user,))
            db.commit()

    def finish(self, user):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM pending_deletions WHERE user_id = ?', (user,))
            db.commit()


class SupabaseAccountAdmin:
    def __init__(self, project, secret, opener=None):
        if not isinstance(secret, str) or not secret or any(char.isspace() for char in secret):
            raise ValueError('A private Supabase administrator key is required.')
        self.project, self.secret = project, secret
        self.opener = opener or build_opener(pipbot.NoRedirect())

    def delete(self, user):
        headers = {'apikey': self.secret, 'Accept': 'application/json', 'Content-Type': 'application/json'}
        if not self.secret.startswith('sb_secret_'):
            headers['Authorization'] = 'Bearer ' + self.secret
        request = Request(self.project + '/auth/v1/admin/users/' + user, method='DELETE',
                          headers=headers, data=b'{"should_soft_delete":false}')
        try:
            with self.opener.open(request, timeout=15) as response:
                if response.status not in (200, 204):
                    raise DeletionUncertain('Account deletion could not be confirmed.')
        except HTTPError as exc:
            exc.close()
            raise DeletionUncertain('Account deletion could not be confirmed.') from None
        except (URLError, OSError, TimeoutError):
            raise DeletionUncertain('Account deletion could not be confirmed.') from None
        confirmation = Request(self.project + '/auth/v1/admin/users/' + user, headers=headers)
        try:
            with self.opener.open(confirmation, timeout=15):
                raise DeletionUncertain('Account deletion could not be confirmed.')
        except HTTPError as exc:
            code = exc.code
            exc.close()
            if code != 404:
                raise DeletionUncertain('Account deletion could not be confirmed.') from None
        except (URLError, OSError, TimeoutError):
            raise DeletionUncertain('Account deletion could not be confirmed.') from None


class AccountDeletion:
    def __init__(self, server, journal, admin):
        self.server, self.journal, self.admin = server, journal, admin

    def delete(self, user):
        server = self.server
        with ExitStack() as stack:
            if server.weekly_search and user in server.weekly_search.allowed_users:
                stack.enter_context(server.weekly_search.user_lock(user))
            if server.breach_monitor and user in server.breach_monitor.allowed_users:
                stack.enter_context(server.breach_monitor.locks[user])
            if server.mail:
                stack.enter_context(server.mail.locked_user(user))
            if server.followups:
                stack.enter_context(server.followups.lock)
            if server.shared:
                stack.enter_context(server.shared.requests.lock)
            if server.private_takeovers:
                stack.enter_context(server.private_takeovers.lock)

            if server.mail and server.mail.vault.list(user):
                raise DeletionBusy('Disconnect your connected email before deleting your account.')
            if server.private_browser_jobs and not server.private_browser_jobs.safe_to_delete_user(user):
                raise DeletionBusy('A private browser request is active or needs support review.')
            if server.browser_jobs and not server.browser_jobs.safe_to_delete_user(user):
                raise DeletionBusy('A browser job is active or needs support review.')
            if not server.jobs.delete_for_user(user):
                raise DeletionBusy('Wait for your active Pip request to finish and try again.')
            self.journal.begin(user)
            try:
                if server.private_browser_jobs and not server.private_browser_jobs.delete_for_user(user):
                    raise DeletionUncertain('A private browser request may still be active.')
                if server.private_takeovers:
                    server.private_takeovers.delete_for_user(user)
                if server.browser_jobs and not server.browser_jobs.delete_for_user(user):
                    raise DeletionUncertain('A browser job may still be active.')
                self.admin.delete(user)
                if server.shared:
                    server.shared.requests.delete_for_user(user)
                if server.followups:
                    server.followups.delete_for_user(user)
                if server.mail:
                    server.mail.vault.delete_user(user)
                server.quota.delete_for_user(user)
                with server.rate_lock:
                    server.rate = {key: value for key, value in server.rate.items() if key[0] != user}
                self.journal.finish(user)
            except (DeletionUncertain, sqlite3.Error, OSError, ValueError, InvalidTag):
                raise DeletionUncertain('Deletion could not be completed or confirmed. Contact support.') from None
