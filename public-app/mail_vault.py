"""Encrypted mailbox credentials and single-use OAuth state."""

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import stat
import time
import uuid
from contextlib import closing

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


PROVIDERS = frozenset(('google', 'microsoft'))
STATE_LIFETIME = 600


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def _private_file(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('Mailbox database must be a private regular file.')
    finally:
        os.close(fd)


class MailVault:
    def __init__(self, path, key):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError('Mailbox encryption key must be 32 bytes.')
        self.path = str(path)
        self.cipher = AESGCM(key)
        _private_file(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS generations (
                    user_id TEXT NOT NULL, provider TEXT NOT NULL, generation INTEGER NOT NULL,
                    PRIMARY KEY (user_id, provider)
                );
                CREATE TABLE IF NOT EXISTS oauth_states (
                    state_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, provider TEXT NOT NULL,
                    generation INTEGER NOT NULL, expires REAL NOT NULL, verifier BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mailboxes (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, provider TEXT NOT NULL,
                    credentials BLOB NOT NULL, UNIQUE (user_id, provider)
                );
            """)

    def _encrypt(self, obj, purpose, user_id, identifier):
        nonce = os.urandom(12)
        aad = json.dumps([purpose, user_id, identifier], separators=(',', ':')).encode()
        return nonce + self.cipher.encrypt(nonce, json.dumps(obj).encode(), aad)

    def _decrypt(self, value, purpose, user_id, identifier):
        aad = json.dumps([purpose, user_id, identifier], separators=(',', ':')).encode()
        return json.loads(self.cipher.decrypt(value[:12], value[12:], aad))

    @staticmethod
    def _validate(user_id, provider):
        try:
            if str(uuid.UUID(user_id)) != user_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Invalid user identifier.') from None
        if provider not in PROVIDERS:
            raise ValueError('Unsupported mailbox provider.')

    def begin(self, user_id, provider, *, now=None):
        self._validate(user_id, provider)
        now = time.time() if now is None else now
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        state_hash = hashlib.sha256(state.encode('ascii')).hexdigest()
        challenge = _b64(hashlib.sha256(verifier.encode('ascii')).digest())
        encrypted = self._encrypt({'verifier': verifier}, 'state', user_id, state_hash)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM oauth_states WHERE expires <= ?', (now,))
            db.execute('INSERT INTO generations VALUES (?, ?, 1) '
                       'ON CONFLICT(user_id, provider) DO UPDATE SET generation = generation + 1',
                       (user_id, provider))
            generation = db.execute('SELECT generation FROM generations WHERE user_id = ? AND provider = ?',
                                    (user_id, provider)).fetchone()[0]
            db.execute('DELETE FROM oauth_states WHERE user_id = ? AND provider = ?', (user_id, provider))
            db.execute('INSERT INTO oauth_states VALUES (?, ?, ?, ?, ?, ?)',
                       (state_hash, user_id, provider, generation, now + STATE_LIFETIME, encrypted))
            db.commit()
        return state, challenge

    def consume(self, state, provider, *, user_id=None, now=None):
        if (provider not in PROVIDERS or not isinstance(state, str) or len(state) != 43
                or not all(c.isascii() and (c.isalnum() or c in '-_') for c in state)):
            return None
        now = time.time() if now is None else now
        state_hash = hashlib.sha256(state.encode('ascii')).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            row = db.execute('SELECT user_id, generation, expires, verifier FROM oauth_states '
                             'WHERE state_hash = ? AND provider = ?', (state_hash, provider)).fetchone()
            if not row or (user_id is not None and row[0] != user_id):
                db.rollback()
                return None
            db.execute('DELETE FROM oauth_states WHERE state_hash = ?', (state_hash,))
            db.commit()
        user_id, generation, expires, encrypted = row
        if expires <= now:
            return None
        verifier = self._decrypt(encrypted, 'state', user_id, state_hash)['verifier']
        return {'user_id': user_id, 'provider': provider, 'generation': generation, 'verifier': verifier}

    def save(self, authorization, credentials):
        user_id, provider = authorization['user_id'], authorization['provider']
        self._validate(user_id, provider)
        if (not isinstance(credentials, dict) or not isinstance(credentials.get('refresh_token'), str)
                or not credentials['refresh_token'] or len(credentials['refresh_token']) > 16384):
            raise ValueError('A refresh token is required.')
        mailbox_id = str(uuid.uuid4())
        encrypted = self._encrypt(credentials, 'mailbox', user_id, mailbox_id)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            row = db.execute('SELECT generation FROM generations WHERE user_id = ? AND provider = ?',
                             (user_id, provider)).fetchone()
            if not row or row[0] != authorization['generation']:
                db.rollback()
                return None
            db.execute('DELETE FROM mailboxes WHERE user_id = ? AND provider = ?', (user_id, provider))
            db.execute('INSERT INTO mailboxes VALUES (?, ?, ?, ?)', (mailbox_id, user_id, provider, encrypted))
            db.execute('UPDATE generations SET generation = generation + 1 WHERE user_id = ? AND provider = ?',
                       (user_id, provider))
            db.commit()
        return mailbox_id

    def get(self, user_id, mailbox_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT provider, credentials FROM mailboxes WHERE user_id = ? AND id = ?',
                             (user_id, mailbox_id)).fetchone()
        if not row:
            return None
        return {'id': mailbox_id, 'provider': row[0],
                'credentials': self._decrypt(row[1], 'mailbox', user_id, mailbox_id)}

    def list(self, user_id):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT id, provider, credentials FROM mailboxes WHERE user_id = ?',
                              (user_id,)).fetchall()
        return [{'id': mailbox_id, 'provider': provider,
                 'address': self._decrypt(encrypted, 'mailbox', user_id, mailbox_id)['address']}
                for mailbox_id, provider, encrypted in rows]

    def counts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute('SELECT provider, COUNT(*) FROM mailboxes GROUP BY provider').fetchall())

    def users_after(self, last_id, limit=100):
        if not isinstance(last_id, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid mailbox cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT user_id FROM generations WHERE user_id > ? '
                              'UNION SELECT user_id FROM oauth_states WHERE user_id > ? '
                              'UNION SELECT user_id FROM mailboxes WHERE user_id > ? '
                              'ORDER BY user_id LIMIT ?', (last_id, last_id, last_id, limit)).fetchall()
            return [row[0] for row in rows]

    def delete_user(self, user_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            for table in ('oauth_states', 'mailboxes', 'generations'):
                db.execute(f'DELETE FROM {table} WHERE user_id = ?', (user_id,))
            db.commit()

    def rotate_refresh_token(self, user_id, mailbox_id, old_token, new_token):
        if not isinstance(new_token, str) or not new_token or len(new_token) > 16384:
            raise ValueError('Invalid refresh token.')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            row = db.execute('SELECT credentials FROM mailboxes WHERE user_id = ? AND id = ?',
                             (user_id, mailbox_id)).fetchone()
            if not row:
                db.rollback()
                return False
            credentials = self._decrypt(row[0], 'mailbox', user_id, mailbox_id)
            if not secrets.compare_digest(credentials['refresh_token'], old_token):
                db.rollback()
                return False
            credentials['refresh_token'] = new_token
            encrypted = self._encrypt(credentials, 'mailbox', user_id, mailbox_id)
            db.execute('UPDATE mailboxes SET credentials = ? WHERE user_id = ? AND id = ?',
                       (encrypted, user_id, mailbox_id))
            db.commit()
        return True
    def disconnect(self, user_id, provider):
        self._validate(user_id, provider)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete = ON')
            db.execute('INSERT INTO generations VALUES (?, ?, 1) '
                       'ON CONFLICT(user_id, provider) DO UPDATE SET generation = generation + 1',
                       (user_id, provider))
            db.execute('DELETE FROM oauth_states WHERE user_id = ? AND provider = ?', (user_id, provider))
            db.execute('DELETE FROM mailboxes WHERE user_id = ? AND provider = ?', (user_id, provider))
            db.commit()
