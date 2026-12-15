"""Provider-independent follow-up scheduling; not connected to the public API."""

import os
import sqlite3
import stat
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('A timezone-aware timestamp is required.')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


class FollowUps:
    """Persist a single follow-up per manually selected conversation.

    The caller must authenticate the user, verify ownership of both references,
    and check the provider for replies before claiming a send.
    """

    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError('Follow-up database must be a private regular file.')
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS followups (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    checklist_id TEXT NOT NULL,
                    mailbox_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK (mode IN ('reminder', 'draft', 'automatic')),
                    due_at TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN
                        ('pending', 'claimed', 'completed', 'replied', 'cancelled', 'uncertain')),
                    UNIQUE (user_id, checklist_id)
                )
            """)
            columns = {row[1] for row in db.execute('PRAGMA table_info(followups)')}
            if 'sent_message_id' not in columns:
                db.execute("ALTER TABLE followups ADD COLUMN sent_message_id TEXT NOT NULL DEFAULT ''")
            if 'monitor_enabled' not in columns:
                db.execute("ALTER TABLE followups ADD COLUMN monitor_enabled INTEGER NOT NULL DEFAULT 0")
            db.commit()

    def create(self, *, id, user_id, checklist_id, mailbox_id, conversation_id, mode, sent_at,
               sent_message_id=''):
        if not all(isinstance(value, str) and value.strip()
                   for value in (id, user_id, checklist_id, mailbox_id, conversation_id)):
            raise ValueError('A user, request, mailbox and selected conversation are required.')
        if mode not in ('reminder', 'draft', 'automatic'):
            raise ValueError('Invalid follow-up mode.')
        sent_at_utc = datetime.fromisoformat(_utc(sent_at))
        due_at = _utc(sent_at_utc + timedelta(days=14))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("DELETE FROM followups WHERE user_id = ? AND checklist_id = ? AND state = 'cancelled'",
                       (user_id, checklist_id))
            db.execute('INSERT INTO followups (id, user_id, checklist_id, mailbox_id, conversation_id, '
                       'mode, due_at, state, sent_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (id, user_id, checklist_id, mailbox_id, conversation_id, mode, due_at, 'pending', sent_message_id))
            db.commit()
        return due_at

    def get(self, user_id, id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM followups WHERE id = ? AND user_id = ?', (id, user_id)).fetchone()
            return dict(row) if row else None

    def pending_for_admin(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, user_id, mode, due_at FROM followups WHERE state = 'pending' "
                              "ORDER BY due_at, id LIMIT 100").fetchall()
            return [dict(row) for row in rows]

    def list_for_user(self, user_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT id, checklist_id, mode, due_at, state, monitor_enabled FROM followups '
                              'WHERE user_id = ? ORDER BY due_at, id LIMIT 200', (user_id,)).fetchall()
            return [dict(row) for row in rows]

    def users_after(self, last_id, limit=100):
        if not isinstance(last_id, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid follow-up cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT DISTINCT user_id FROM followups WHERE user_id > ? '
                              'ORDER BY user_id LIMIT ?', (last_id, limit)).fetchall()
            return [row[0] for row in rows]

    def pending_after(self, last_id, limit=100):
        if not isinstance(last_id, str) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid follow-up cursor.')
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, user_id, checklist_id, mailbox_id, conversation_id, sent_message_id "
                              "FROM followups WHERE state = 'pending' AND monitor_enabled = 1 "
                              "AND sent_message_id <> '' AND id > ? "
                              "ORDER BY id LIMIT ?", (last_id, limit)).fetchall()
            return [dict(row) for row in rows]

    def set_monitoring(self, user_id, id, enabled):
        if not isinstance(enabled, bool):
            raise ValueError('Monitoring choice must be explicit.')
        with self.lock:
            with closing(sqlite3.connect(self.path)) as db:
                cursor = db.execute("UPDATE followups SET monitor_enabled = ? WHERE id = ? AND user_id = ? "
                                    "AND state = 'pending' AND sent_message_id <> ''",
                                    (int(enabled), id, user_id))
                db.commit()
                return cursor.rowcount == 1

    def stop(self, user_id, id, *, replied):
        state = 'replied' if replied else 'cancelled'
        with self.lock:
            with closing(sqlite3.connect(self.path)) as db:
                cursor = db.execute("UPDATE followups SET state = ? WHERE id = ? AND user_id = ? AND state = 'pending'",
                                    (state, id, user_id))
                db.commit()
                return cursor.rowcount == 1

    def cancel_for_mailbox(self, user_id, mailbox_id):
        with self.lock:
            with closing(sqlite3.connect(self.path)) as db:
                cursor = db.execute("UPDATE followups SET state = 'cancelled' WHERE user_id = ? "
                                    "AND mailbox_id = ? AND state = 'pending'", (user_id, mailbox_id))
                db.commit()
                return cursor.rowcount

    def delete_for_user(self, user_id):
        with self.lock:
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('PRAGMA secure_delete = ON')
                db.execute('DELETE FROM followups WHERE user_id = ?', (user_id,))
                db.commit()

    def claim(self, user_id, id, now):
        """Claim a due action once. Call only after a successful fresh reply check."""
        with closing(sqlite3.connect(self.path)) as db:
            cursor = db.execute("UPDATE followups SET state = 'claimed' "
                                "WHERE id = ? AND user_id = ? AND state = 'pending' AND due_at <= ?",
                                (id, user_id, _utc(now)))
            db.commit()
            return cursor.rowcount == 1

    def finish(self, user_id, id, *, outcome):
        if outcome not in ('completed', 'uncertain'):
            raise ValueError('Invalid outcome.')
        with closing(sqlite3.connect(self.path)) as db:
            cursor = db.execute("UPDATE followups SET state = ? WHERE id = ? AND user_id = ? AND state = 'claimed'",
                                (outcome, id, user_id))
            db.commit()
            return cursor.rowcount == 1
