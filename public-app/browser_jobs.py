"""Private queue for the local-only browser mock."""
import os
import secrets
import sqlite3
import time
from contextlib import closing


JOB_LIMIT = 100
USER_ACTIVE_LIMIT = 1
ACTIVE_STATES = ('queued', 'running', 'awaiting_review', 'approved')
_UNSETTLED = "(state IN ('running', 'awaiting_review', 'approved', 'failed') OR (state = 'rejected' AND outcome IS NULL))"


class BrowserJobs:
    def __init__(self, path):
        self.path = str(path)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        with closing(self.connect()) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS browser_jobs (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN
                    ('queued', 'running', 'awaiting_review', 'approved', 'rejected', 'completed', 'failed')),
                outcome TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS browser_jobs_owner_created '
                       'ON browser_jobs(owner, created_at DESC)')
            db.commit()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout = 5000')
        return db

    def create(self, owner):
        now = int(time.time())
        job_id = secrets.token_hex(16)
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("DELETE FROM browser_jobs WHERE state IN ('completed', 'rejected', 'failed') "
                       'AND updated_at < ?', (now - 7 * 86400,))
            total = db.execute('SELECT COUNT(*) FROM browser_jobs WHERE state IN '
                               "('queued', 'running', 'awaiting_review', 'approved')").fetchone()[0]
            active = db.execute('SELECT COUNT(*) FROM browser_jobs WHERE owner = ? AND state IN '
                                "('queued', 'running', 'awaiting_review', 'approved')", (owner,)).fetchone()[0]
            if total >= JOB_LIMIT or active >= USER_ACTIVE_LIMIT:
                db.rollback()
                return None
            db.execute('INSERT INTO browser_jobs (id, owner, state, created_at, updated_at) '
                       "VALUES (?, ?, 'queued', ?, ?)", (job_id, owner, now, now))
            db.commit()
        return {'id': job_id, 'state': 'queued'}

    def list_for_user(self, owner):
        with closing(self.connect()) as db:
            db.execute("DELETE FROM browser_jobs WHERE state IN ('completed', 'rejected', 'failed') "
                       'AND updated_at < ?', (int(time.time()) - 7 * 86400,))
            rows = db.execute('SELECT id, state, outcome, created_at FROM browser_jobs '
                              'WHERE owner = ? ORDER BY created_at DESC LIMIT 10', (owner,)).fetchall()
        return [dict(row) for row in rows]

    def delete_for_user(self, owner):
        """Delete idle rows; callers must block new jobs and stop untracked workers."""
        with closing(self.connect()) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('BEGIN IMMEDIATE')
            active = db.execute('SELECT 1 FROM browser_jobs WHERE owner = ? AND ' + _UNSETTLED + ' LIMIT 1',
                                (owner,)).fetchone()
            if active:
                db.rollback()
                return False
            db.execute('DELETE FROM browser_jobs WHERE owner = ?', (owner,))
            db.commit()
        return True

    def safe_to_delete_user(self, owner):
        with closing(self.connect()) as db:
            return db.execute('SELECT 1 FROM browser_jobs WHERE owner = ? AND ' + _UNSETTLED + ' LIMIT 1',
                              (owner,)).fetchone() is None

    def review(self, owner, job_id, approve):
        state = 'approved' if approve else 'rejected'
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute("UPDATE browser_jobs SET state = ?, updated_at = ? "
                                 "WHERE id = ? AND owner = ? AND state = 'awaiting_review'",
                                 (state, int(time.time()), job_id, owner)).rowcount
            db.commit()
        return changed == 1

    def dismiss(self, owner, job_id):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute("DELETE FROM browser_jobs WHERE id = ? AND owner = ? "
                                 "AND state IN ('rejected', 'completed', 'failed')", (job_id, owner)).rowcount
            db.commit()
        return changed == 1

    def claim(self):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE browser_jobs SET state = 'failed', outcome = 'mock_run_failed', updated_at = ? "
                       "WHERE state IN ('running', 'awaiting_review', 'approved') AND updated_at < ?",
                       (int(time.time()), int(time.time()) - 3600))
            row = db.execute("SELECT id FROM browser_jobs WHERE state = 'queued' "
                             'ORDER BY created_at LIMIT 1').fetchone()
            if row:
                db.execute("UPDATE browser_jobs SET state = 'running', updated_at = ? "
                           "WHERE id = ? AND state = 'queued'", (int(time.time()), row['id']))
            db.commit()
        return {'id': row['id']} if row else None

    def await_review(self, job_id):
        with closing(self.connect()) as db:
            changed = db.execute("UPDATE browser_jobs SET state = 'awaiting_review', updated_at = ? "
                                 "WHERE id = ? AND state = 'running'", (int(time.time()), job_id)).rowcount
        return changed == 1

    def decision(self, job_id):
        with closing(self.connect()) as db:
            row = db.execute('SELECT state FROM browser_jobs WHERE id = ?', (job_id,)).fetchone()
        if not row:
            return None
        if row['state'] == 'approved':
            return 'approved'
        if row['state'] == 'rejected':
            return 'rejected'
        if row['state'] == 'awaiting_review':
            return 'pending'
        return None

    def finish(self, job_id, success):
        now = int(time.time())
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT state FROM browser_jobs WHERE id = ?', (job_id,)).fetchone()
            if not row:
                db.rollback()
                return False
            if row['state'] == 'rejected':
                db.execute("UPDATE browser_jobs SET updated_at = ?, outcome = 'not_submitted' WHERE id = ?",
                           (now, job_id))
            elif row['state'] == 'approved':
                db.execute("UPDATE browser_jobs SET state = ?, updated_at = ?, outcome = ? WHERE id = ?",
                           ('completed' if success else 'failed', now,
                            'mock_request_received' if success else 'mock_run_failed', job_id))
            elif row['state'] in ('running', 'awaiting_review'):
                db.execute("UPDATE browser_jobs SET state = 'failed', updated_at = ?, "
                           "outcome = 'mock_run_failed' WHERE id = ?", (now, job_id))
            else:
                db.rollback()
                return False
            db.commit()
        return True
