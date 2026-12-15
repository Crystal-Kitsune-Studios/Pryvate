"""Encrypted staging for explicitly approved private browser requests."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mail_vault import _private_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import optout
import pipbot

JOB_LIMIT = 100
REVIEW_LIFETIME = 3600


class PrivateBrowserJobs:
    def __init__(self, path, key):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError('Browser job encryption key must be 32 bytes.')
        self.path = str(path)
        self.cipher = AESGCM(key)
        _private_file(self.path)
        with closing(self.connect()) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS private_browser_jobs (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                revision TEXT NOT NULL,
                payload BLOB,
                state TEXT NOT NULL CHECK (state IN
                    ('review', 'ready', 'running', 'rejected', 'awaiting_email',
                     'uncertain', 'failed', 'challenge_required')),
                lease_hash TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(private_browser_jobs)')}
            schema = db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' "
                                "AND name = 'private_browser_jobs'").fetchone()['sql']
            if (columns != {'id', 'owner', 'revision', 'payload', 'state', 'lease_hash', 'created_at', 'updated_at'}
                    or "'challenge_required'" not in schema):
                raise RuntimeError('Incompatible private browser database schema; use a new database or migrate it safely.')
            db.execute('CREATE INDEX IF NOT EXISTS private_browser_jobs_owner '
                       'ON private_browser_jobs(owner, created_at DESC)')
            db.commit()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout = 5000')
        db.execute('PRAGMA secure_delete = ON')
        return db

    @staticmethod
    def _owner(owner):
        try:
            if str(uuid.UUID(owner)) != owner:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Invalid account identifier.') from None

    @staticmethod
    def _aad(job_id, owner, revision):
        return json.dumps(['private-browser-job', job_id, owner, revision],
                          separators=(',', ':')).encode()

    def create(self, owner, listing, email):
        self._owner(owner)
        if (not isinstance(listing, str) or not 1 <= len(listing) <= 1500
                or not isinstance(email, str) or not 3 <= len(email) <= 254
                or any(ord(char) < 33 or ord(char) == 127 for char in listing + email)
                or not re.fullmatch(r'[^@]+@[^@]+\.[^@]+', email)):
            raise ValueError('Invalid request details.')
        try:
            listing = optout.clean_listing_url(listing, optout.EMAIL_BROKERS['spokeo'])
        except pipbot.PipError:
            raise ValueError('Invalid Spokeo listing URL.') from None
        job_id, revision = secrets.token_hex(16), secrets.token_hex(16)
        nonce = os.urandom(12)
        data = json.dumps({'listing': listing, 'email': email},
                          separators=(',', ':')).encode()
        encrypted = nonce + self.cipher.encrypt(nonce, data, self._aad(job_id, owner, revision))
        now = int(time.time())
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db, now)
            active = db.execute(
                "SELECT 1 FROM private_browser_jobs WHERE owner = ? "
                "AND state IN ('review', 'ready', 'running') LIMIT 1", (owner,)).fetchone()
            count = db.execute("SELECT COUNT(*) FROM private_browser_jobs "
                               "WHERE state IN ('review', 'ready', 'running')").fetchone()[0]
            if active or count >= JOB_LIMIT:
                db.rollback()
                return None
            db.execute('INSERT INTO private_browser_jobs '
                       '(id, owner, revision, payload, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (job_id, owner, revision, encrypted, 'review', now, now))
            db.commit()
        return {'id': job_id, 'revision': revision}

    def preview(self, owner, job_id):
        self._owner(owner)
        with closing(self.connect()) as db:
            self._expire(db, int(time.time()))
            row = db.execute("SELECT id, owner, revision, payload FROM private_browser_jobs "
                             "WHERE id = ? AND owner = ? AND state = 'review'",
                             (job_id, owner)).fetchone()
        if not row:
            return None
        payload = row['payload']
        data = self.cipher.decrypt(payload[:12], payload[12:],
                                   self._aad(row['id'], row['owner'], row['revision']))
        return {'id': job_id, 'revision': row['revision'], **json.loads(data)}

    def review(self, owner, job_id, revision, approve):
        self._owner(owner)
        if not isinstance(approve, bool) or not isinstance(revision, str):
            raise ValueError('Invalid review decision.')
        with closing(self.connect()) as db:
            self._expire(db, int(time.time()))
            changed = db.execute(
                "UPDATE private_browser_jobs SET state = ?, payload = CASE WHEN ? THEN payload ELSE NULL END, "
                "updated_at = ? WHERE id = ? AND owner = ? AND revision = ? AND state = 'review'",
                ('ready' if approve else 'rejected', approve, int(time.time()),
                 job_id, owner, revision)).rowcount
        return changed == 1

    def claim(self):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db, int(time.time()))
            row = db.execute("SELECT id, owner, revision, payload FROM private_browser_jobs "
                             "WHERE state = 'ready' ORDER BY created_at, id LIMIT 1").fetchone()
            if not row:
                db.commit()
                return None
            payload = row['payload']
            data = self.cipher.decrypt(payload[:12], payload[12:],
                                       self._aad(row['id'], row['owner'], row['revision']))
            details = json.loads(data)
            lease = secrets.token_hex(32)
            lease_hash = hashlib.sha256(lease.encode()).hexdigest()
            db.execute("UPDATE private_browser_jobs SET state = 'running', updated_at = ?, lease_hash = ? "
                       "WHERE id = ?", (int(time.time()), lease_hash, row['id']))
            db.commit()
        return {'id': row['id'], 'lease': lease, **details}

    def finish(self, job_id, lease, outcome):
        if (not isinstance(lease, str) or not re.fullmatch(r'[0-9a-f]{64}', lease)
                or outcome not in ('awaiting_email', 'uncertain', 'failed', 'challenge_required')):
            raise ValueError('Invalid browser job outcome.')
        lease_hash = hashlib.sha256(lease.encode()).hexdigest()
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db, int(time.time()))
            changed = db.execute("UPDATE private_browser_jobs SET state = ?, payload = NULL, lease_hash = NULL, "
                                 "updated_at = ? WHERE id = ? AND state = 'running' AND lease_hash = ?",
                                 (outcome, int(time.time()), job_id, lease_hash)).rowcount
            db.commit()
        return changed == 1

    def lease_owner(self, job_id, lease):
        if (not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id)
                or not isinstance(lease, str) or not re.fullmatch(r'[0-9a-f]{64}', lease)):
            raise ValueError('Invalid browser job lease.')
        lease_hash = hashlib.sha256(lease.encode()).hexdigest()
        with closing(self.connect()) as db:
            self._expire(db, int(time.time()))
            row = db.execute(
                "SELECT owner FROM private_browser_jobs WHERE id = ? AND state = 'running' AND lease_hash = ?",
                (job_id, lease_hash)).fetchone()
        return row['owner'] if row else None

    def status(self, owner, job_id):
        self._owner(owner)
        with closing(self.connect()) as db:
            self._expire(db, int(time.time()))
            row = db.execute('SELECT id, state, created_at, updated_at FROM private_browser_jobs '
                             'WHERE owner = ? AND id = ?', (owner, job_id)).fetchone()
        return dict(row) if row else None

    def list_for_user(self, owner):
        self._owner(owner)
        with closing(self.connect()) as db:
            self._expire(db, int(time.time()))
            rows = db.execute('SELECT id, state, created_at, updated_at FROM private_browser_jobs '
                              'WHERE owner = ? ORDER BY created_at DESC, id DESC LIMIT 10', (owner,)).fetchall()
        return [dict(row) for row in rows]

    def delete_for_user(self, owner):
        """Delete idle rows; callers must block new jobs and coordinate workers."""
        self._owner(owner)
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT 1 FROM private_browser_jobs WHERE owner = ? "
                                "AND state IN ('running', 'uncertain') LIMIT 1", (owner,)).fetchone()
            if active:
                db.rollback()
                return False
            db.execute('DELETE FROM private_browser_jobs WHERE owner = ?', (owner,))
            db.commit()
        return True

    def safe_to_delete_user(self, owner):
        self._owner(owner)
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM private_browser_jobs WHERE owner = ? "
                              "AND state IN ('running', 'uncertain') LIMIT 1", (owner,)).fetchone() is None

    @staticmethod
    def _expire(db, now):
        db.execute("UPDATE private_browser_jobs SET state = 'failed', payload = NULL, updated_at = ? "
                   "WHERE state IN ('review', 'ready') AND updated_at < ?",
                   (now, now - REVIEW_LIFETIME))
        db.execute("UPDATE private_browser_jobs SET state = 'uncertain', payload = NULL, lease_hash = NULL, "
                   "updated_at = ? WHERE state = 'running' AND updated_at < ?", (now, now - 900))
