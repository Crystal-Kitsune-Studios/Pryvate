"""Private, per-user outbox for shared-mailbox requests.

The caller must validate checklist ownership and supply a restricted ownership
guard. One process must own this database and serialize all dispatches.
"""

import json
import fcntl
import os
import sqlite3
import threading
import uuid
import weakref
from contextlib import closing
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mail_vault import _private_file
from shared_inbox import new_request_message_id

SENDER = 'pip@pryvate.me'
RECIPIENTS = {'whitepages': 'privacyrequest@whitepages.com', 'spokeo': 'privacy@spokeo.com'}
EXTRA_RECIPIENTS = {'whitepages': frozenset({'support@whitepages.com'})}


def allowed_recipient(broker, recipient):
    return isinstance(recipient, str) and broker in RECIPIENTS and (recipient == RECIPIENTS[broker]
                                     or recipient in EXTRA_RECIPIENTS.get(broker, ()))


class SharedRequestError(Exception):
    pass


def _uuid(value):
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('A canonical account and checklist ID are required.') from None
    return value


def _time(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('A timezone-aware timestamp is required.')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


class SharedRequests:
    def __init__(self, path, key):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError('A 32-byte encryption key is required.')
        self.path = str(path)
        self.cipher = AESGCM(key)
        self.lock = threading.RLock()
        lock_path = self.path + '.lock'
        _private_file(lock_path)
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock_fd)
            raise SharedRequestError('Another process owns the shared mailbox database.') from None
        self._lock_finalizer = weakref.finalize(self, os.close, lock_fd)
        try:
            _private_file(self.path)
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("""
                CREATE TABLE IF NOT EXISTS shared_requests (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, checklist_id TEXT NOT NULL,
                    broker TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE,
                    draft BLOB NOT NULL, due_at TEXT, followup_message_id TEXT,
                    listing_next_at TEXT, listing_checked_at TEXT, listing_hint TEXT, listing_previous TEXT,
                    state TEXT NOT NULL CHECK (state IN
                        ('prepared', 'initial_sending', 'waiting', 'review', 'followup_sending',
                         'followup_sent', 'uncertain', 'cancelled')),
                    UNIQUE (user_id, checklist_id)
                )
                """)
                db.execute("CREATE TABLE IF NOT EXISTS matching_profiles "
                           "(user_id TEXT PRIMARY KEY, profile BLOB NOT NULL)")
                db.execute("""CREATE TABLE IF NOT EXISTS weekly_searches (
                    user_id TEXT PRIMARY KEY, profile BLOB NOT NULL, results BLOB,
                    next_at TEXT NOT NULL, last_at TEXT, status TEXT NOT NULL
                )""")
                db.execute("""CREATE TABLE IF NOT EXISTS breach_addresses (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, payload BLOB NOT NULL,
                    next_at TEXT, last_at TEXT, status TEXT NOT NULL
                )""")
                db.execute("""CREATE TABLE IF NOT EXISTS breach_verification_limits (
                    user_id TEXT PRIMARY KEY, window_start TEXT NOT NULL, count INTEGER NOT NULL,
                    last_sent TEXT NOT NULL
                )""")
                columns = {row[1] for row in db.execute('PRAGMA table_info(shared_requests)')}
                for column in ('followup_message_id', 'listing_next_at', 'listing_checked_at',
                               'listing_hint', 'listing_previous'):
                    if column not in columns:
                        db.execute(f'ALTER TABLE shared_requests ADD COLUMN {column} TEXT')
                if 'state_rejection' not in columns:
                    db.execute('ALTER TABLE shared_requests ADD COLUMN state_rejection INTEGER NOT NULL DEFAULT 0')
                # A process interrupted during delivery cannot know whether the message went out.
                db.execute("UPDATE shared_requests SET state = 'uncertain' "
                           "WHERE state IN ('initial_sending', 'followup_sending')")
                db.commit()
        except BaseException:
            self.close()
            raise

    def close(self):
        self._lock_finalizer()

    def prepare(self, user_id, checklist_id, broker, draft, *, consent):
        _uuid(user_id)
        _uuid(checklist_id)
        if consent is not True:
            raise ValueError('Explicit authorization for the request and follow-up is required.')
        if broker not in RECIPIENTS or not isinstance(draft, dict):
            raise ValueError('Unsupported broker request.')
        if (draft.get('from') != SENDER or not allowed_recipient(broker, draft.get('to'))
                or not isinstance(draft.get('subject'), str) or not 1 <= len(draft['subject']) <= 200
                or any(ord(char) < 32 or ord(char) == 127 for char in draft['subject'])
                or not isinstance(draft.get('body'), str) or not 1 <= len(draft['body']) <= 10000):
            raise ValueError('Invalid broker request.')
        request_id, message_id = str(uuid.uuid4()), new_request_message_id()
        nonce = os.urandom(12)
        aad = json.dumps([request_id, user_id, checklist_id], separators=(',', ':')).encode()
        encrypted = nonce + self.cipher.encrypt(nonce, json.dumps(draft).encode(), aad)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO shared_requests (id, user_id, checklist_id, broker, message_id, draft, state) "
                       "VALUES (?, ?, ?, ?, ?, ?, 'prepared')",
                       (request_id, user_id, checklist_id, broker, message_id, encrypted))
            db.commit()
        return request_id

    def get(self, user_id, request_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT id, checklist_id, broker, due_at, state FROM shared_requests '
                             'WHERE user_id = ? AND id = ?', (user_id, request_id)).fetchone()
            return dict(row) if row else None

    def reply_context(self, user_id, request_id):
        _uuid(user_id)
        _uuid(request_id)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT checklist_id, message_id, followup_message_id, state FROM shared_requests '
                             'WHERE user_id = ? AND id = ?', (user_id, request_id)).fetchone()
            return dict(row) if row and row['state'] == 'review' else None

    def list_for_user(self, user_id):
        _uuid(user_id)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT id, checklist_id, broker, due_at, state, listing_checked_at, listing_hint '
                              'FROM shared_requests '
                              'WHERE user_id = ? ORDER BY rowid DESC LIMIT 200', (user_id,)).fetchall()
            return [dict(row) for row in rows]

    def preview(self, user_id, request_id):
        with self.lock:
            row = self._row(user_id, request_id)
            if not row or row['state'] != 'prepared':
                raise SharedRequestError('Request is unavailable or already attempted.')
            return self._draft(row)

    def has_state_rejection(self, user_id, broker, state):
        _uuid(user_id)
        if broker not in RECIPIENTS:
            raise ValueError('Unsupported broker request.')
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT * FROM shared_requests WHERE user_id = ? AND broker = ? AND state_rejection = 1',
                              (user_id, broker)).fetchall()
            for row in rows:
                draft = self._draft(row)
                if draft.get('state_rejection') is True and (state is None or draft.get('routing_state') == state):
                    return True
            return False

    def record_state_rejection(self, user_id, request_id, state=None):
        with self.lock:
            row = self._row(user_id, request_id)
            if not row or row['state'] != 'review':
                raise SharedRequestError('No reply is awaiting review.')
            draft = self._draft(row)
            original_state = draft.get('routing_state')
            if not original_state and not state:
                raise SharedRequestError('Enter the state where you lived when this request was made.')
            if original_state and state and original_state != state:
                raise SharedRequestError('The state does not match the state recorded for this request.')
            if not original_state:
                draft['routing_state'] = state
            draft['state_rejection'] = True
            nonce = os.urandom(12)
            aad = json.dumps([row['id'], row['user_id'], row['checklist_id']], separators=(',', ':')).encode()
            encrypted = nonce + self.cipher.encrypt(nonce, json.dumps(draft).encode(), aad)
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('PRAGMA secure_delete = ON')
                changed = db.execute("UPDATE shared_requests SET draft = ?, state_rejection = 1 "
                                     "WHERE user_id = ? AND id = ? AND state = 'review'",
                                     (encrypted, user_id, request_id))
                db.commit()
                if changed.rowcount != 1:
                    raise SharedRequestError('Request is no longer available.')

    def waiting_after(self, last_id, limit=100):
        if not isinstance(last_id, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid shared-request cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, user_id FROM shared_requests WHERE state IN ('waiting', 'followup_sent') "
                              "AND id > ? ORDER BY id LIMIT ?", (last_id, limit)).fetchall()
            return [dict(row) for row in rows]

    def users_after(self, last_user, limit=100):
        if not isinstance(last_user, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid account cleanup cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT user_id FROM (SELECT user_id FROM shared_requests UNION '
                              'SELECT user_id FROM matching_profiles UNION '
                              'SELECT user_id FROM breach_addresses UNION '
                              'SELECT user_id FROM breach_verification_limits) WHERE user_id > ? '
                              'ORDER BY user_id LIMIT ?', (last_user, limit)).fetchall()
            return [row[0] for row in rows]

    def listings_due_after(self, last_id, now, limit=100):
        if not isinstance(last_id, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid listing cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, user_id FROM shared_requests "
                              "WHERE state IN ('waiting', 'review', 'followup_sent') "
                              "AND listing_next_at <= ? AND id > ? ORDER BY id LIMIT ?",
                              (_time(now), last_id, limit)).fetchall()
            return [dict(row) for row in rows]

    def delete_for_user(self, user_id):
        _uuid(user_id)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM shared_requests WHERE user_id = ?', (user_id,))
            db.execute('DELETE FROM matching_profiles WHERE user_id = ?', (user_id,))
            db.execute('DELETE FROM weekly_searches WHERE user_id = ?', (user_id,))
            db.execute('DELETE FROM breach_addresses WHERE user_id = ?', (user_id,))
            db.execute('DELETE FROM breach_verification_limits WHERE user_id = ?', (user_id,))
            db.commit()

    def save_profile(self, user_id, profile):
        _uuid(user_id)
        if (not isinstance(profile, dict) or not {'names', 'locations', 'addresses'} <= set(profile)
                or set(profile) - {'names', 'locations', 'addresses', 'birthday', 'phone'}):
            raise ValueError('Invalid matching profile.')
        normalized = {}
        for field in ('names', 'locations', 'addresses'):
            values = profile[field]
            if not isinstance(values, list) or len(values) > 10:
                raise ValueError('Use at most 10 entries per profile field.')
            cleaned = []
            for value in values:
                if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
                    raise ValueError('Each profile entry must be a single line of text.')
                value = ' '.join(value.split())
                if not value or len(value) > 150:
                    raise ValueError('Profile entries must be between 1 and 150 characters.')
                cleaned.append(value)
            normalized[field] = cleaned
        if not normalized['names']:
            raise ValueError('Add at least one name.')
        for field in ('birthday', 'phone'):
            if field not in profile:
                continue
            value = profile[field]
            if not isinstance(value, str) or len(value) > 100 or any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError('Invalid matching profile details.')
            value = value.strip()
            if field == 'birthday' and value:
                try:
                    if datetime.strptime(value, '%Y-%m-%d').date().isoformat() != value:
                        raise ValueError()
                except ValueError:
                    raise ValueError('Enter a valid birth date.') from None
            normalized[field] = value
        nonce = os.urandom(12)
        aad = json.dumps(['matching-profile', user_id], separators=(',', ':')).encode()
        encrypted = nonce + self.cipher.encrypt(nonce, json.dumps(normalized).encode(), aad)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('INSERT INTO matching_profiles (user_id, profile) VALUES (?, ?) '
                       'ON CONFLICT(user_id) DO UPDATE SET profile = excluded.profile', (user_id, encrypted))
            db.commit()

    def get_profile(self, user_id):
        _uuid(user_id)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT profile FROM matching_profiles WHERE user_id = ?', (user_id,)).fetchone()
            if row is None:
                return None
            aad = json.dumps(['matching-profile', user_id], separators=(',', ':')).encode()
            return json.loads(self.cipher.decrypt(row[0][:12], row[0][12:], aad))

    def delete_profile(self, user_id):
        _uuid(user_id)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM matching_profiles WHERE user_id = ?', (user_id,))
            db.execute('DELETE FROM weekly_searches WHERE user_id = ?', (user_id,))
            db.commit()

    def cancel(self, user_id, request_id):
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            result = db.execute("UPDATE shared_requests SET state = 'cancelled' WHERE user_id = ? AND id = ? "
                                "AND state IN ('prepared', 'waiting', 'followup_sent', 'review')", (user_id, request_id))
            db.commit()
            return result.rowcount == 1

    def _row(self, user_id, request_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM shared_requests WHERE user_id = ? AND id = ?',
                             (user_id, request_id)).fetchone()
            return dict(row) if row else None

    def _transition(self, request_id, before, after, due_at=None, followup_message_id=None, listing_next_at=None):
        with closing(sqlite3.connect(self.path)) as db:
            result = db.execute('UPDATE shared_requests SET state = ?, due_at = COALESCE(?, due_at), '
                                'followup_message_id = COALESCE(?, followup_message_id), '
                                'listing_next_at = COALESCE(?, listing_next_at) WHERE id = ? AND state = ?',
                                (after, due_at, followup_message_id, listing_next_at, request_id, before))
            db.commit()
            return result.rowcount == 1

    def _draft(self, row):
        aad = json.dumps([row['id'], row['user_id'], row['checklist_id']], separators=(',', ':')).encode()
        raw = row['draft']
        return json.loads(self.cipher.decrypt(raw[:12], raw[12:], aad))

    def send_initial(self, user_id, request_id, *, guard, send, now):
        """Send once; any interrupted or failed delivery remains uncertain."""
        due_at = _time(now + timedelta(days=14))
        with self.lock:
            row = self._row(user_id, request_id)
            if not row or row['state'] != 'prepared':
                raise SharedRequestError('Request is unavailable or already attempted.')
            with guard(user_id, row['checklist_id']) as owned:
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                draft = self._draft(row)
                if self.has_state_rejection(user_id, row['broker'], draft.get('routing_state')):
                    raise SharedRequestError('A state-based rejection was recorded for this broker. Use its opt-out process instead.')
                if not self._transition(request_id, 'prepared', 'initial_sending'):
                    raise SharedRequestError('Request is no longer available.')
                try:
                    send(draft, row['message_id'], None)
                except Exception:
                    self._transition(request_id, 'initial_sending', 'uncertain')
                    raise SharedRequestError('Delivery is uncertain; it will not be retried automatically.') from None
                listing_next = _time(now + timedelta(days=3)) if draft.get('listing') else None
                if not self._transition(request_id, 'initial_sending', 'waiting', due_at, listing_next_at=listing_next):
                    raise SharedRequestError('Delivery state is unavailable; review before retrying.')

    def check_listing(self, user_id, request_id, *, guard, check, now):
        timestamp = _time(now)
        with self.lock:
            row = self._row(user_id, request_id)
            if (not row or row['state'] not in ('waiting', 'review', 'followup_sent')
                    or not row['listing_next_at'] or row['listing_next_at'] > timestamp):
                return False
            with guard(user_id, row['checklist_id']) as owned:
                if owned is False:
                    if not self._transition(request_id, row['state'], 'cancelled'):
                        raise SharedRequestError('Request is no longer available.')
                    return False
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                draft = self._draft(row)
                result, _note = check(draft.get('listing'), row['broker'])
                if result not in ('live', 'gone', 'unknown'):
                    raise SharedRequestError('Listing check returned an invalid result.')
                hint = ('page_returned' if result == 'live' and row['listing_previous'] == 'gone'
                        else {'live': 'page_found', 'gone': 'not_found', 'unknown': 'unknown'}[result])
                previous = result if result in ('live', 'gone') else row['listing_previous']
                next_at = _time(now + timedelta(days=1 if result == 'unknown' else 7))
                with closing(sqlite3.connect(self.path)) as db:
                    changed = db.execute('UPDATE shared_requests SET listing_next_at = ?, listing_checked_at = ?, '
                                         'listing_hint = ?, listing_previous = ? WHERE id = ? AND state = ?',
                                         (next_at, timestamp, hint, previous, request_id, row['state']))
                    db.commit()
                    if changed.rowcount != 1:
                        raise SharedRequestError('Request is no longer available.')
                return True

    def send_followup(self, user_id, request_id, *, guard, check, send, now):
        """Check the conversation and send at most one authorized, due follow-up."""
        timestamp = _time(now)
        with self.lock:
            row = self._row(user_id, request_id)
            if not row or row['state'] not in ('waiting', 'followup_sent') or not row['due_at']:
                return False
            with guard(user_id, row['checklist_id']) as owned:
                if owned is False:
                    if not self._transition(request_id, row['state'], 'cancelled'):
                        raise SharedRequestError('Request is no longer available.')
                    return False
                if owned is not True:
                    raise SharedRequestError('Account or checklist ownership is unavailable.')
                # Only a trusted, provider-specific verifier may report an acknowledgment.
                result = check(row['broker'], row['message_id'], row['followup_message_id'])
                if result not in ('none', 'verified_acknowledgment', 'review'):
                    raise SharedRequestError('Inbox check returned an invalid result.')
                if result == 'review':
                    if not self._transition(request_id, row['state'], 'review'):
                        raise SharedRequestError('Request is no longer available.')
                    return False
                if row['state'] == 'followup_sent':
                    return False
                if row['due_at'] > timestamp:
                    return False
                draft = self._draft(row)
                followup = {
                    'from': SENDER,
                    'to': draft['to'],
                    'subject': 'Re: ' + draft['subject'],
                    'body': ('Hello,\n\nI am following up on the privacy request below. '
                             'Please let me know its status and any next steps.\n\nThank you,\nPip\n\n'
                             'Original request:\n\n' + draft['body']),
                }
                followup_id = new_request_message_id()
                if not self._transition(request_id, 'waiting', 'followup_sending', followup_message_id=followup_id):
                    raise SharedRequestError('Request is no longer available.')
                try:
                    send(followup, followup_id, row['message_id'])
                except Exception:
                    self._transition(request_id, 'followup_sending', 'uncertain')
                    raise SharedRequestError('Delivery is uncertain; it will not be retried automatically.') from None
                if not self._transition(request_id, 'followup_sending', 'followup_sent'):
                    raise SharedRequestError('Delivery state is unavailable; review before retrying.')
                return True
