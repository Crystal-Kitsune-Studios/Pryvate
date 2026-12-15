"""Opt-in, test-account-only weekly searches of the public web."""

import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pipbot
from cryptography.exceptions import InvalidTag

from followup_monitor import OwnershipUnavailable
from shared_requests import SharedRequestError, _time, _uuid


def query_for(profile):
    values = [
        (profile['names'][0], 'Name', True),
        (next(iter(profile['locations']), ''), 'Location', False),
        (next(iter(profile['addresses']), ''), 'Address', False),
        (profile.get('birthday', ''), 'Birth date', False),
        (profile.get('phone', ''), 'Phone', False),
    ]
    return ' '.join(filter(None, (pipbot.clean_identity(value, label, required)
                                 for value, label, required in values)))


class WeeklySearch:
    def __init__(self, requests, allowed_users, account_guard, search, *, clock=None):
        if not allowed_users or not callable(account_guard) or not callable(search):
            raise ValueError('Weekly searches require a test allowlist and account verification.')
        self.requests = requests
        self.allowed_users = frozenset(allowed_users)
        self.account_guard, self.search = account_guard, search
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.cursor = ''
        self.user_locks = {user: threading.RLock() for user in self.allowed_users}

    def user_lock(self, user):
        return self.user_locks[user]

    def _encrypt(self, user, kind, value):
        nonce = os.urandom(12)
        aad = json.dumps(['weekly-search', user, kind], separators=(',', ':')).encode()
        return nonce + self.requests.cipher.encrypt(nonce, json.dumps(value).encode(), aad)

    def _decrypt(self, user, kind, value):
        aad = json.dumps(['weekly-search', user, kind], separators=(',', ':')).encode()
        return json.loads(self.requests.cipher.decrypt(value[:12], value[12:], aad))

    def enable(self, user, consent, confirmed_profile):
        _uuid(user)
        if user not in self.allowed_users or consent is not True:
            raise ValueError('Explicit consent and an enabled test account are required.')
        with self.user_lock(user), self.requests.lock:
            with self.account_guard(user) as exists:
                if exists is not True:
                    raise SharedRequestError('Account verification is unavailable.')
                profile = self.requests.get_profile(user)
                if not profile:
                    raise ValueError('Save a matching profile before enabling weekly searches.')
                if {**{'birthday': '', 'phone': ''}, **profile} != confirmed_profile:
                    raise ValueError('Save or reload your profile before confirming weekly searches.')
                query_for(profile)
                selected = {field: profile[field][:1] for field in ('names', 'locations', 'addresses')}
                selected.update({field: profile.get(field, '') for field in ('birthday', 'phone')})
                snapshot = self._encrypt(user, 'profile', selected)
                next_at = _time(self.clock() + timedelta(days=7))
                with closing(sqlite3.connect(self.requests.path)) as db:
                    db.execute('PRAGMA secure_delete = ON')
                    db.execute("""INSERT INTO weekly_searches (user_id, profile, next_at, status)
                                  VALUES (?, ?, ?, 'scheduled')
                                  ON CONFLICT(user_id) DO UPDATE SET profile=excluded.profile,
                                  results=NULL, next_at=excluded.next_at, last_at=NULL, status='scheduled'""",
                               (user, snapshot, next_at))
                    db.commit()

    def disable(self, user):
        _uuid(user)
        with self.user_lock(user), closing(sqlite3.connect(self.requests.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM weekly_searches WHERE user_id = ?', (user,))
            db.commit()

    def status(self, user):
        _uuid(user)
        with self.user_lock(user), closing(sqlite3.connect(self.requests.path)) as db:
            row = db.execute('SELECT next_at, last_at, status, results FROM weekly_searches WHERE user_id = ?',
                             (user,)).fetchone()
            if not row:
                return {'enabled': False, 'results': []}
            results = self._decrypt(user, 'results', row[3]) if row[3] else []
            return {'enabled': True, 'next_at': row[0], 'last_at': row[1], 'status': row[2],
                    'results': [{**result, 'broker_domain': pipbot.broker_search_domain(result.get('url'))}
                                for result in results]}

    def run_once(self):
        now = self.clock()
        with closing(sqlite3.connect(self.requests.path)) as db:
            row = db.execute('SELECT user_id FROM weekly_searches WHERE user_id > ? AND next_at <= ? '
                             'ORDER BY user_id LIMIT 1', (self.cursor, _time(now))).fetchone()
        if not row:
            self.cursor = ''
            return {'checked': 0, 'unavailable': 0}
        user = row[0]
        self.cursor = user
        if user not in self.allowed_users:
            with closing(sqlite3.connect(self.requests.path)) as db:
                db.execute('PRAGMA secure_delete = ON')
                db.execute('DELETE FROM weekly_searches WHERE user_id = ?', (user,))
                db.commit()
            return {'checked': 0, 'unavailable': 0}
        with self.user_lock(user):
            try:
                with closing(sqlite3.connect(self.requests.path)) as db:
                    row = db.execute('SELECT profile FROM weekly_searches WHERE user_id = ? AND next_at <= ?',
                                     (user, _time(now))).fetchone()
                if not row:
                    return {'checked': 0, 'unavailable': 0}
                with self.account_guard(user) as exists:
                    if exists is False:
                        self.disable(user)
                        return {'checked': 0, 'unavailable': 0}
                    if exists is not True:
                        raise OwnershipUnavailable('Account verification is unavailable.')
                    profile = self._decrypt(user, 'profile', row[0])
                    query = query_for(profile)
                    # Record the attempt first, so a restart cannot repeat it immediately.
                    with closing(sqlite3.connect(self.requests.path)) as db:
                        db.execute('PRAGMA secure_delete = ON')
                        db.execute("UPDATE weekly_searches SET next_at=?, last_at=?, status='interrupted', results=NULL "
                                   "WHERE user_id=?",
                                   (_time(now + timedelta(days=7)), _time(now), user))
                        db.commit()
                    try:
                        results = self.search(user, query)
                        if not isinstance(results, list):
                            raise SharedRequestError('Invalid search result.')
                        encrypted_results = self._encrypt(user, 'results', results[:20])
                        status = 'complete'
                    except (pipbot.PipError, SharedRequestError, OSError, ValueError):
                        encrypted_results = None
                        status = 'failed'
                    with closing(sqlite3.connect(self.requests.path)) as db:
                        db.execute('UPDATE weekly_searches SET results=?, status=? WHERE user_id=?',
                                   (encrypted_results, status, user))
                        db.commit()
                    return {'checked': 1, 'unavailable': int(status == 'failed')}
            except (OwnershipUnavailable, sqlite3.Error, InvalidTag, ValueError, pipbot.PipError):
                return {'checked': 0, 'unavailable': 1}
