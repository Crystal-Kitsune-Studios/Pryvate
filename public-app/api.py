#!/usr/bin/env python3
"""Authenticated public Pip API. Bind locally behind a separately secured HTTPS proxy."""
import base64
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener
from cryptography.exceptions import InvalidTag

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import pipbot
import server as preview
from browser_jobs import BrowserJobs
from private_browser_takeover import Takeovers

MAX_BODY = 32000
MAX_AUTH_RESPONSE = 65536
SLOTS = threading.BoundedSemaphore(4)
AI_SLOT = threading.BoundedSemaphore(1)
TAKEOVER_SLOTS = threading.BoundedSemaphore(20)
DAILY_USER_LIMIT = 20
DAILY_TOTAL_LIMIT = 100
JOB_TTL = 300


class AuthUnavailable(Exception):
    pass


class QuotaUnavailable(Exception):
    pass


class AccountActivity:
    """Coordinate authenticated requests with a deletion in this API process."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = {}
        self.deleting = set()
        self.sealed = set()

    def enter(self, user):
        with self.lock:
            if user in self.deleting or user in self.sealed:
                return False
            self.active[user] = self.active.get(user, 0) + 1
            return True

    def leave(self, user):
        with self.lock:
            count = self.active[user] - 1
            if count:
                self.active[user] = count
            else:
                del self.active[user]

    def begin_deletion(self, user):
        with self.lock:
            if user in self.deleting or user in self.sealed or self.active.get(user, 0):
                return False
            self.deleting.add(user)
            return True

    def end_deletion(self, user, *, seal):
        with self.lock:
            if seal:
                self.sealed.add(user)
            self.deleting.remove(user)


class DailyQuota:
    def __init__(self, path):
        self.path = str(path)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=2)) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS usage (day TEXT NOT NULL, user_id TEXT NOT NULL, '
                           'count INTEGER NOT NULL, PRIMARY KEY (day, user_id))')

    def allow(self, user, day=None):
        day = day or datetime.now(timezone.utc).date().isoformat()
        try:
            with closing(sqlite3.connect(self.path, timeout=2, isolation_level=None)) as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('DELETE FROM usage WHERE day < ?', (day,))
                total = db.execute('SELECT COALESCE(SUM(count), 0) FROM usage WHERE day = ?', (day,)).fetchone()[0]
                row = db.execute('SELECT count FROM usage WHERE day = ? AND user_id = ?', (day, user)).fetchone()
                if total >= DAILY_TOTAL_LIMIT or (row and row[0] >= DAILY_USER_LIMIT):
                    db.execute('ROLLBACK')
                    return False
                db.execute('INSERT INTO usage (day, user_id, count) VALUES (?, ?, 1) '
                           'ON CONFLICT(day, user_id) DO UPDATE SET count = count + 1', (day, user))
                db.execute('COMMIT')
                return True
        except sqlite3.Error as exc:
            raise QuotaUnavailable('Usage tracking is unavailable.') from exc

    def delete_for_user(self, user):
        with closing(sqlite3.connect(self.path, timeout=2)) as db:
            db.execute('PRAGMA secure_delete = ON')
            db.execute('DELETE FROM usage WHERE user_id = ?', (user,))
            db.commit()


class AIJobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}

    def start(self, user, server, path, data):
        job_id = uuid.uuid4().hex
        with self.lock:
            if len(self.jobs) >= 100:
                return None
            self.jobs[job_id] = {'user': user, 'state': 'pending'}

        def run():
            try:
                worker = JobHandler(server)
                if path == '/api/ask':
                    worker.ask(data)
                else:
                    worker.email(data)
                result = worker.result
            except Exception:
                print('Pip AI job encountered an internal error; request details omitted.', file=sys.stderr)
                result = (500, {'error': 'Pip could not complete the request.'})
            finally:
                AI_SLOT.release()
            with self.lock:
                self.jobs[job_id] = {'user': user, 'state': 'done', 'result': result}
            timer = threading.Timer(JOB_TTL, self.expire, args=(job_id,))
            timer.daemon = True
            timer.start()

        try:
            threading.Thread(target=run, daemon=True).start()
        except Exception:
            with self.lock:
                self.jobs.pop(job_id, None)
            raise
        return job_id

    def expire(self, job_id):
        with self.lock:
            self.jobs.pop(job_id, None)

    def get(self, user, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job['user'] != user:
                return None
            return job.copy()

    def delete_for_user(self, user):
        """Remove results only after workers finish; callers must block new jobs."""
        with self.lock:
            if any(job['user'] == user and job['state'] == 'pending' for job in self.jobs.values()):
                return False
            for job_id in [key for key, job in self.jobs.items() if job['user'] == user]:
                del self.jobs[job_id]
            return True


class JobHandler(preview.Handler):
    def __init__(self, server):
        self.server = server
        self.result = (500, {'error': 'Pip could not complete the request.'})

    def send_json(self, status, obj):
        self.result = (status, obj)


def verify_user(project, key, token, opener=None):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,4096}', token):
        return None
    request = Request(project + '/auth/v1/user', headers={
        'apikey': key, 'Authorization': 'Bearer ' + token, 'Accept': 'application/json'
    })
    opener = opener or build_opener(pipbot.NoRedirect())
    try:
        with opener.open(request, timeout=8) as response:
            data = response.read(MAX_AUTH_RESPONSE + 1)
            if len(data) > MAX_AUTH_RESPONSE:
                raise AuthUnavailable('Authentication service returned an oversized response.')
            user = json.loads(data)
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            return None
        raise AuthUnavailable('Authentication service is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise AuthUnavailable('Authentication service is unavailable.') from None
    if not isinstance(user, dict) or not user.get('email_confirmed_at'):
        return None
    try:
        user_id = str(uuid.UUID(user['id']))
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    request = Request(project + '/rest/v1/rpc/pryvate_mfa_authorized', data=b'{}', headers={
        'apikey': key, 'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
        'Content-Type': 'application/json',
    })
    try:
        with opener.open(request, timeout=8) as response:
            data = response.read(MAX_AUTH_RESPONSE + 1)
            if len(data) > MAX_AUTH_RESPONSE:
                raise AuthUnavailable('Authentication service returned an oversized response.')
            authorized = json.loads(data)
    except HTTPError as exc:
        exc.close()
        raise AuthUnavailable('Authentication service is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise AuthUnavailable('Authentication service is unavailable.') from None
    if not isinstance(authorized, bool):
        raise AuthUnavailable('Authentication service returned an invalid response.')
    return user_id if authorized else None


def verify_fresh_deletion_user(project, key, token, opener=None, now=None):
    """Verify the token with Supabase before examining its authentication history."""
    user_id = verify_user(project, key, token, opener)
    if not user_id:
        return None
    try:
        parts = token.split('.')
        if len(parts) != 3 or not all(parts):
            return None
        payload = parts[1] + '=' * (-len(parts[1]) % 4)
        claims = json.loads(base64.b64decode(payload, altchars=b'-_', validate=True))
        if not isinstance(claims, dict) or claims.get('sub') != user_id:
            return None
        methods = claims.get('amr')
        if not isinstance(methods, list) or claims.get('aal') not in ('aal1', 'aal2'):
            return None
        timestamp = time.time() if now is None else now

        def recent(method):
            return any(isinstance(item, dict) and item.get('method') == method
                       and type(item.get('timestamp')) is int
                       and timestamp - 300 <= item['timestamp'] <= timestamp + 30
                       for item in methods)

        if not recent('password') or (claims['aal'] == 'aal2' and not recent('totp')):
            return None
        return user_id
    except (ValueError, UnicodeError, TypeError):
        return None


def owns_checklist(project, key, token, checklist_id, opener=None):
    try:
        if str(uuid.UUID(checklist_id)) != checklist_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid checklist entry.') from None
    query = urlencode({'id': 'eq.' + checklist_id, 'select': 'id', 'limit': '1'})
    request = Request(project + '/rest/v1/pryvate_checklist?' + query, headers={
        'apikey': key, 'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
    })
    opener = opener or build_opener(pipbot.NoRedirect())
    try:
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_AUTH_RESPONSE + 1)
            if len(raw) > MAX_AUTH_RESPONSE:
                raise AuthUnavailable('Checklist service returned an oversized response.')
            data = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        raise AuthUnavailable('Checklist service is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise AuthUnavailable('Checklist service is unavailable.') from None
    if not isinstance(data, list):
        raise AuthUnavailable('Checklist service returned an invalid response.')
    return len(data) == 1 and isinstance(data[0], dict) and data[0].get('id') == checklist_id


def shared_checklist_entry(project, key, token, checklist_id, opener=None):
    try:
        if str(uuid.UUID(checklist_id)) != checklist_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid checklist entry.') from None
    query = urlencode({'id': 'eq.' + checklist_id, 'select': 'id,broker,listing_url', 'limit': '1'})
    request = Request(project + '/rest/v1/pryvate_checklist?' + query, headers={
        'apikey': key, 'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
    })
    opener = opener or build_opener(pipbot.NoRedirect())
    try:
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_AUTH_RESPONSE + 1)
            if len(raw) > MAX_AUTH_RESPONSE:
                raise AuthUnavailable('Checklist service returned an oversized response.')
            data = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        raise AuthUnavailable('Checklist service is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise AuthUnavailable('Checklist service is unavailable.') from None
    if not isinstance(data, list) or len(data) > 1:
        raise AuthUnavailable('Checklist service returned an invalid response.')
    if not data:
        return None
    row = data[0]
    if (not isinstance(row, dict) or row.get('id') != checklist_id
            or not isinstance(row.get('broker'), str) or not isinstance(row.get('listing_url'), str)):
        raise AuthUnavailable('Checklist service returned an invalid response.')
    return row


def mark_checklist_submitted(project, key, token, checklist_id, opener=None):
    try:
        if str(uuid.UUID(checklist_id)) != checklist_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid checklist entry.') from None
    query = urlencode({'id': 'eq.' + checklist_id, 'select': 'id'})
    request = Request(project + '/rest/v1/pryvate_checklist?' + query,
                      data=json.dumps({
                          'status': 'submitted',
                          'updated_at': datetime.now(timezone.utc).isoformat(),
                      }).encode(),
                      headers={
                          'apikey': key, 'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
                          'Content-Type': 'application/json', 'Prefer': 'return=representation',
                      }, method='PATCH')
    opener = opener or build_opener(pipbot.NoRedirect())
    try:
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_AUTH_RESPONSE + 1)
            if len(raw) > MAX_AUTH_RESPONSE:
                raise AuthUnavailable('Checklist service returned an oversized response.')
            data = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        raise AuthUnavailable('Checklist service is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise AuthUnavailable('Checklist service is unavailable.') from None
    if not isinstance(data, list) or len(data) > 1:
        raise AuthUnavailable('Checklist service returned an invalid response.')
    if not data:
        return False
    if not isinstance(data[0], dict) or data[0].get('id') != checklist_id:
        raise AuthUnavailable('Checklist service returned an invalid response.')
    return True


class PublicServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, *, project, key, origin, tavily_key, quota, verify=verify_user,
                 mail=None, admin=None, followups=None, verify_checklist=owns_checklist,
                 shared=None, get_shared_entry=shared_checklist_entry, browser_jobs=None, worker_token=None,
                 browser_users=(), private_browser_jobs=None, private_worker_token=None, private_browser_users=()):
        parsed = urlsplit(project)
        if (parsed.scheme != 'https' or not parsed.hostname or not parsed.hostname.endswith('.supabase.co')
                or parsed.username or parsed.password or parsed.port or parsed.path not in ('', '/')
                or parsed.query or parsed.fragment):
            raise ValueError('SUPABASE_URL must be an HTTPS Supabase project URL.')
        if not key.startswith('sb_publishable_'):
            raise ValueError('SUPABASE_PUBLISHABLE_KEY must be a publishable key.')
        parts = urlsplit(origin)
        if parts.scheme != 'https' or not parts.hostname or parts.path or parts.query or parts.fragment or parts.username or parts.password:
            raise ValueError('PUBLIC_ORIGIN must be the exact HTTPS site origin.')
        if not tavily_key:
            raise ValueError('TAVILY_API_KEY is required.')
        super().__init__(address, handler)
        self.project = project.rstrip('/')
        self.key = key
        self.origin = origin
        self.tavily_key = tavily_key
        self.verify = verify
        self.quota = quota
        self.mail = mail
        self.admin = admin
        self.followups = followups
        self.monitor = None
        self.shared = shared
        self.shared_monitor = None
        self.shared_listing_monitor = None
        self.weekly_search = None
        self.weekly_monitor = None
        self.breach_monitor = None
        self.breach_worker = None
        self.get_shared_entry = get_shared_entry
        self.verify_checklist = verify_checklist
        self.jobs = AIJobs()
        self.account_activity = AccountActivity()
        self.account_deletion = None
        self.deletion_users = frozenset()
        self.verify_deletion = verify_fresh_deletion_user
        self.browser_jobs = browser_jobs
        self.worker_token = worker_token
        self.browser_users = frozenset(browser_users)
        if (browser_jobs is None) != (worker_token is None):
            raise ValueError('Browser job storage and worker token must be configured together.')
        if worker_token is not None and len(worker_token) < 32:
            raise ValueError('PIP_WORKER_TOKEN must contain at least 32 characters.')
        if browser_jobs and not self.browser_users:
            raise ValueError('PIP_BROWSER_TEST_USERS must contain at least one account ID.')
        for user_id in self.browser_users:
            if not isinstance(user_id, str) or str(uuid.UUID(user_id)) != user_id:
                raise ValueError('PIP_BROWSER_TEST_USERS contains an invalid account ID.')
        self.private_browser_jobs = private_browser_jobs
        self.private_takeovers = None
        self.private_worker_token = private_worker_token
        self.private_browser_users = frozenset(private_browser_users)
        if (private_browser_jobs is None) != (private_worker_token is None):
            raise ValueError('Private browser storage and worker token must be configured together.')
        if private_worker_token is not None and len(private_worker_token) < 32:
            raise ValueError('Private browser worker token must contain at least 32 characters.')
        if private_browser_jobs and not self.private_browser_users:
            raise ValueError('Private browser requests require a test account allowlist.')
        for user_id in self.private_browser_users:
            if not isinstance(user_id, str) or str(uuid.UUID(user_id)) != user_id:
                raise ValueError('Private browser allowlist contains an invalid account ID.')
        self.rate_lock = threading.Lock()
        self.rate = {}

    def allow(self, user, takeover=False):
        now = time.monotonic()
        key = (user, 'takeover' if takeover else 'general')
        limit = 60 if takeover else 10
        with self.rate_lock:
            self.rate = {k: v for k, v in self.rate.items() if now - v[0] < 60}
            start, count = self.rate.get(key, (now, 0))
            if count >= limit or (key not in self.rate and len(self.rate) >= 10000):
                return False
            self.rate[key] = (start, count + 1)
            return True


class Handler(preview.Handler):
    def delete_account(self):
        if not self.server.account_deletion:
            return self.send_json(404, {'error': 'Account deletion is not available. Contact support.'})
        if self.headers.get('Origin') != self.server.origin:
            return self.send_json(403, {'error': 'Invalid origin.'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.send_json(415, {'error': 'JSON required.'})
        authorization = self.headers.get('Authorization', '')
        if not authorization.startswith('Bearer '):
            return self.send_json(401, {'error': 'Sign in again before deleting your account.'})
        try:
            length = int(self.headers.get('Content-Length', '-1'))
            if length < 0 or length > 1024:
                return self.send_json(413, {'error': 'Input is too large.'})
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            if data != {'confirm': 'DELETE'}:
                raise ValueError()
        except (ValueError, UnicodeError, OSError):
            return self.send_json(400, {'error': 'Confirm permanent deletion to continue.'})
        if not SLOTS.acquire(blocking=False):
            return self.send_json(429, {'error': 'Pip is busy; please wait.'})
        user = None
        started = False
        seal = False
        try:
            try:
                user = self.server.verify_deletion(self.server.project, self.server.key, authorization[7:])
            except AuthUnavailable:
                return self.send_json(503, {'error': 'Authentication service is unavailable.'})
            if not user:
                return self.send_json(401, {'error': 'Sign in again and verify your authenticator before deleting.'})
            if user not in self.server.deletion_users:
                return self.send_json(403, {'error': 'Self-service deletion is not available for this account. Contact support.'})
            if not self.server.allow(user):
                return self.send_json(429, {'error': 'Too many requests; please wait a minute.'})
            if not self.server.account_activity.begin_deletion(user):
                return self.send_json(409, {'error': 'Wait for active requests to finish or contact support.'})
            started = True
            seal = True
            from account_deletion import DeletionBusy, DeletionUncertain
            try:
                self.server.account_deletion.delete(user)
            except DeletionBusy as exc:
                seal = False
                return self.send_json(409, {'error': str(exc)})
            except (DeletionUncertain, sqlite3.Error, OSError, ValueError, InvalidTag):
                seal = True
                print('Account deletion needs operator review; details omitted.', file=sys.stderr)
                return self.send_json(503, {'error': 'Deletion could not be completed or confirmed. Contact support.'})
            return self.send_json(200, {'deleted': True})
        finally:
            if started:
                self.server.account_activity.end_deletion(user, seal=seal)
            SLOTS.release()

    def private_worker_post(self):
        if not self.server.private_browser_jobs or not self.server.private_worker_token:
            return self.send_json(404, {'error': 'Not found.'})
        if not hmac.compare_digest(self.headers.get('Authorization', ''),
                                   'Bearer ' + self.server.private_worker_token):
            return self.send_json(401, {'error': 'Worker authentication failed.'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.send_json(415, {'error': 'JSON required.'})
        try:
            length = int(self.headers.get('Content-Length', '-1'))
            limit = 500000 if self.path == '/api/private-worker/takeover-frame' else 1024
            if length < 0 or length > limit:
                return self.send_json(413, {'error': 'Input is too large.'})
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError()
            if self.path == '/api/private-worker/claim':
                if data:
                    raise ValueError()
                return self.send_json(200, {'job': self.server.private_browser_jobs.claim()})
            if self.path in ('/api/private-worker/takeover-frame', '/api/private-worker/takeover-wait'):
                takeovers = self.server.private_takeovers
                if not takeovers:
                    return self.send_json(404, {'error': 'Takeover is not enabled.'})
                job_id, lease = data.get('id'), data.get('lease')
                if self.path.endswith('/takeover-frame'):
                    if set(data) != {'id', 'lease', 'image', 'reason'}:
                        raise ValueError()
                    with takeovers.lock:
                        owner = self.server.private_browser_jobs.lease_owner(job_id, lease)
                        if not owner:
                            return self.send_json(409, {'error': 'Job is no longer running.'})
                        result = takeovers.publish(job_id, owner, data['image'], data['reason'])
                    if result is None:
                        return self.send_json(409, {'error': 'Takeover is unavailable.'})
                    return self.send_json(200, {'session': result[0], 'sequence': result[1]})
                if (set(data) != {'id', 'lease', 'session', 'sequence'}
                        or not isinstance(data['session'], str) or type(data['sequence']) is not int):
                    raise ValueError()
                if not self.server.private_browser_jobs.lease_owner(job_id, lease):
                    return self.send_json(409, {'error': 'Job is no longer running.'})
                if not TAKEOVER_SLOTS.acquire(blocking=False):
                    return self.send_json(429, {'error': 'Takeover service is busy.'})
                try:
                    action = takeovers.wait(job_id, data['session'], data['sequence'])
                finally:
                    TAKEOVER_SLOTS.release()
                return self.send_json(200, {'action': action})
            if (set(data) != {'id', 'lease', 'outcome'}
                    or not isinstance(data['id'], str) or not re.fullmatch(r'[0-9a-f]{32}', data['id'])):
                raise ValueError()
            if not self.server.private_browser_jobs.finish(data['id'], data['lease'], data['outcome']):
                return self.send_json(409, {'error': 'Job is no longer running.'})
            if self.server.private_takeovers:
                self.server.private_takeovers.close(data['id'])
            return self.send_json(200, {'ok': True})
        except (ValueError, UnicodeError, OSError):
            return self.send_json(400, {'error': 'Invalid input.'})
        except (sqlite3.Error, InvalidTag):
            print('Private browser storage is unavailable.', file=sys.stderr)
            return self.send_json(503, {'error': 'Private browser storage is unavailable.'})

    def worker_post(self):
        if not self.server.browser_jobs or not self.server.worker_token:
            return self.send_json(404, {'error': 'Not found.'})
        if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + self.server.worker_token):
            return self.send_json(401, {'error': 'Worker authentication failed.'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.send_json(415, {'error': 'JSON required.'})
        try:
            length = int(self.headers.get('Content-Length', '-1'))
            if length < 0 or length > 1024:
                return self.send_json(413, {'error': 'Input is too large.'})
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeError, OSError):
            return self.send_json(400, {'error': 'Invalid input.'})
        jobs = self.server.browser_jobs
        try:
            if self.path == '/api/worker/claim':
                if data:
                    return self.send_json(400, {'error': 'Invalid input.'})
                return self.send_json(200, {'job': jobs.claim()})
            job_id = data.get('id')
            if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id):
                return self.send_json(400, {'error': 'Invalid job.'})
            if self.path == '/api/worker/await-review':
                if set(data) != {'id'} or not jobs.await_review(job_id):
                    return self.send_json(409, {'error': 'Job is no longer running.'})
                return self.send_json(200, {'ok': True})
            if self.path == '/api/worker/decision':
                if set(data) != {'id'}:
                    return self.send_json(400, {'error': 'Invalid input.'})
                decision = jobs.decision(job_id)
                if decision is None:
                    return self.send_json(409, {'error': 'Job is no longer awaiting review.'})
                return self.send_json(200, {'decision': decision})
            if self.path == '/api/worker/finish':
                if set(data) != {'id', 'success'} or not isinstance(data['success'], bool):
                    return self.send_json(400, {'error': 'Invalid input.'})
                if not jobs.finish(job_id, data['success']):
                    return self.send_json(409, {'error': 'Job cannot be completed in its current state.'})
                return self.send_json(200, {'ok': True})
        except sqlite3.Error:
            print('Browser job storage is unavailable.', file=sys.stderr)
            return self.send_json(503, {'error': 'Browser job storage is unavailable.'})
        return self.send_json(404, {'error': 'Not found.'})

    def admin_identity(self):
        if not self.server.admin:
            self.send_json(404, {'error': 'Not found.'})
            return None
        from admin_auth import AdminAuthUnavailable
        try:
            identity = self.server.admin.verify(self.headers.get('Cf-Access-Jwt-Assertion', ''))
        except AdminAuthUnavailable:
            self.send_json(503, {'error': 'Administrator authentication is unavailable.'})
            return None
        if not identity:
            self.send_json(403, {'error': 'Administrator access denied.'})
        return identity

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path in ('/admin', '/admin.js', '/api/admin/overview'):
            if not self.admin_identity():
                return
            if parsed.path == '/admin' or parsed.path == '/admin.js':
                filename = 'admin.html' if parsed.path == '/admin' else 'admin.js'
                content_type = 'text/html; charset=utf-8' if filename.endswith('.html') else 'application/javascript; charset=utf-8'
                try:
                    return self.send_bytes(200, (Path(__file__).parent / filename).read_bytes(), content_type)
                except OSError:
                    return self.send_json(503, {'error': 'Administrator panel is unavailable.'})
            try:
                counts = self.server.mail.vault.counts() if self.server.mail else None
                pending = self.server.followups.pending_for_admin() if self.server.followups else None
                def worker_status(worker):
                    running = worker and worker.thread and worker.thread.is_alive()
                    return ('running' if worker.healthy else 'degraded') if running else 'not running'
                return self.send_json(200, {'service': {'api': 'running', 'mailbox_connections': counts,
                                                         'followup_worker': worker_status(self.server.monitor),
                                                         'shared_mailbox_worker': worker_status(self.server.shared_monitor),
                                                         'shared_listing_worker': worker_status(self.server.shared_listing_monitor)},
                                            'followups': pending})
            except sqlite3.Error:
                print('Administrator status storage is unavailable.', file=sys.stderr)
                return self.send_json(503, {'error': 'Administrator status is unavailable.'})
        match = re.fullmatch(r'/api/mail/oauth/(google|microsoft)/callback', parsed.path)
        if match and self.server.mail and match.group(1) in self.server.mail.clients:
            try:
                values = parse_qs(parsed.query, max_num_fields=12)
                state = values.get('state', [])
                code = values.get('code', [])
                if (len(state) != 1 or len(code) != 1 or len(state[0]) != 43
                        or len(code[0]) > 4096 or not re.fullmatch(r'[A-Za-z0-9_-]{43}', state[0])):
                    raise ValueError()
                fragment = 'mail-callback?' + urlencode({'provider': match.group(1), 'state': state[0], 'code': code[0]})
            except ValueError:
                fragment = 'mail-callback?error=1'
            self.send_response(303)
            self.send_header('Location', '/#' + fragment)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_json(404, {'error': 'Not found.'})

    def do_POST(self):
        self.connection.settimeout(10)
        if self.path == '/api/account/delete':
            return self.delete_account()
        if self.path in ('/api/private-worker/claim', '/api/private-worker/finish',
                         '/api/private-worker/takeover-frame', '/api/private-worker/takeover-wait'):
            return self.private_worker_post()
        worker_paths = ('/api/worker/claim', '/api/worker/await-review',
                        '/api/worker/decision', '/api/worker/finish')
        if self.path in worker_paths:
            return self.worker_post()
        if self.path == '/api/admin/followups/cancel':
            identity = self.admin_identity()
            if not identity:
                return
            if self.headers.get('Origin') != self.server.origin:
                return self.send_json(403, {'error': 'Invalid origin.'})
            if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                return self.send_json(415, {'error': 'JSON required.'})
            if not self.server.followups:
                return self.send_json(503, {'error': 'Follow-up storage is not configured.'})
            try:
                length = int(self.headers.get('Content-Length', '-1'))
                if length < 0 or length > 1024:
                    return self.send_json(413, {'error': 'Input is too large.'})
                data = json.loads(self.rfile.read(length).decode('utf-8'))
                followup_id, owner = data['id'], data['user_id']
                if not isinstance(followup_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', followup_id):
                    raise ValueError()
                if not isinstance(owner, str) or str(uuid.UUID(owner)) != owner:
                    raise ValueError()
            except (ValueError, KeyError, TypeError, UnicodeError, OSError):
                return self.send_json(400, {'error': 'Invalid follow-up.'})
            try:
                if not self.server.followups.stop(owner, followup_id, replied=False):
                    return self.send_json(409, {'error': 'Follow-up is no longer pending.'})
            except sqlite3.Error:
                return self.send_json(503, {'error': 'Follow-up storage is unavailable.'})
            print(f'Administrator {identity} cancelled follow-up {followup_id}.', file=sys.stderr)
            return self.send_json(200, {'message': 'Follow-up cancelled.'})
        mail_paths = ('/api/mail/list', '/api/mail/start', '/api/mail/finish', '/api/mail/disconnect',
                      '/api/mail/recent', '/api/mail/link', '/api/mail/linked', '/api/mail/unlink',
                      '/api/mail/check', '/api/mail/monitor')
        shared_paths = ('/api/shared/list', '/api/shared/prepare', '/api/shared/preview', '/api/shared/reply',
                        '/api/shared/state-rejection',
                        '/api/shared/send', '/api/shared/cancel', '/api/shared/profile/get',
                        '/api/shared/profile/save', '/api/shared/profile/delete',
                        '/api/shared/weekly/get', '/api/shared/weekly/enable', '/api/shared/weekly/disable')
        browser_paths = ('/api/browser-jobs/create', '/api/browser-jobs/list', '/api/browser-jobs/review',
                         '/api/browser-jobs/dismiss')
        private_browser_paths = ('/api/private-browser/create', '/api/private-browser/list', '/api/private-browser/preview',
                                 '/api/private-browser/review', '/api/private-browser/status',
                                 '/api/private-browser/takeover')
        breach_paths = ('/api/breach/list', '/api/breach/start', '/api/breach/confirm',
                        '/api/breach/remove', '/api/breach/resolve')
        if self.path not in ('/api/search', '/api/email', '/api/ask', '/api/job', '/api/features') + mail_paths + shared_paths + browser_paths + private_browser_paths + breach_paths:
            return self.send_json(404, {'error': 'Not found.'})
        if self.headers.get('Origin') != self.server.origin:
            return self.send_json(403, {'error': 'Invalid origin.'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.send_json(415, {'error': 'JSON required.'})
        authorization = self.headers.get('Authorization', '')
        if not authorization.startswith('Bearer '):
            return self.send_json(401, {'error': 'Sign in to use Pip.'})
        if not SLOTS.acquire(blocking=False):
            return self.send_json(429, {'error': 'Pip is busy; please wait.'})
        activity_user = None
        try:
            try:
                user = self.server.verify(self.server.project, self.server.key, authorization[7:])
            except AuthUnavailable:
                return self.send_json(503, {'error': 'Authentication service is unavailable.'})
            if not user:
                return self.send_json(401, {'error': 'Your session is invalid or expired.'})
            if not self.server.account_activity.enter(user):
                return self.send_json(409, {'error': 'Account deletion is in progress or requires support.'})
            activity_user = user
            try:
                length = int(self.headers.get('Content-Length', '-1'))
                if length < 0 or length > MAX_BODY:
                    return self.send_json(413, {'error': 'Input is too large.'})
                data = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(data, dict):
                    raise ValueError()
            except (ValueError, UnicodeError, OSError):
                return self.send_json(400, {'error': 'Invalid input.'})
            if self.path == '/api/job':
                job_id = data.get('id')
                if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id):
                    return self.send_json(400, {'error': 'Invalid job.'})
                job = self.server.jobs.get(user, job_id)
                if not job:
                    return self.send_json(404, {'error': 'Pip request expired or is unavailable.'})
                if job['state'] == 'pending':
                    return self.send_json(202, {'pending': True})
                return self.send_json(*job['result'])
            takeover_rate = (self.path == '/api/private-browser/takeover'
                             and self.server.private_takeovers is not None
                             and self.server.private_browser_jobs is not None
                             and user in self.server.private_browser_users)
            if not self.server.allow(user, takeover=takeover_rate):
                return self.send_json(429, {'error': 'Too many requests; please wait a minute.',
                                            'retry_after_seconds': 61})
            if self.path in private_browser_paths:
                jobs = self.server.private_browser_jobs
                if not jobs:
                    return self.send_json(503, {'error': 'Private browser requests are not configured.'})
                if user not in self.server.private_browser_users:
                    return self.send_json(403, {'error': 'Private browser requests are available to test accounts only.'})
                try:
                    if self.path == '/api/private-browser/create':
                        if (set(data) != {'listing', 'email', 'verified', 'authorized'}
                                or data['verified'] is not True or data['authorized'] is not True):
                            raise ValueError()
                        if not self.server.quota.allow(user):
                            return self.send_json(429, {'error': 'Daily Pip limit reached.'})
                        job = jobs.create(user, data['listing'], data['email'])
                        if not job:
                            return self.send_json(409, {'error': 'A request is already active or the queue is full.'})
                        return self.send_json(201, job)
                    if self.path == '/api/private-browser/list':
                        if data:
                            raise ValueError()
                        return self.send_json(200, {'jobs': jobs.list_for_user(user)})
                    job_id = data.get('id')
                    if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id):
                        raise ValueError()
                    if self.path == '/api/private-browser/review':
                        if set(data) != {'id', 'revision', 'approve'}:
                            raise ValueError()
                        if not jobs.review(user, job_id, data['revision'], data['approve']):
                            return self.send_json(409, {'error': 'Review expired or is unavailable.'})
                        return self.send_json(200, {'state': 'ready' if data['approve'] else 'rejected'})
                    if self.path == '/api/private-browser/takeover':
                        takeovers = self.server.private_takeovers
                        status = jobs.status(user, job_id)
                        if not takeovers or not status or status['state'] != 'running':
                            return self.send_json(404, {'error': 'Takeover is unavailable.'})
                        if set(data) == {'id'}:
                            result = takeovers.view(job_id, user)
                            if result is None:
                                return self.send_json(404, {'error': 'Takeover is unavailable.'})
                            return self.send_json(200, result)
                        if set(data) != {'id', 'session', 'sequence', 'action'}:
                            raise ValueError()
                        if not takeovers.act(job_id, user, data['session'], data['sequence'], data['action']):
                            return self.send_json(409, {'error': 'Takeover view has changed or expired.'})
                        return self.send_json(200, {'ok': True})
                    if set(data) != {'id'}:
                        raise ValueError()
                    result = jobs.preview(user, job_id) if self.path.endswith('/preview') else jobs.status(user, job_id)
                    if not result:
                        return self.send_json(404, {'error': 'Request not found.'})
                    return self.send_json(200, result)
                except ValueError:
                    return self.send_json(400, {'error': 'Invalid request details.'})
                except QuotaUnavailable:
                    return self.send_json(503, {'error': 'Pip is temporarily unavailable.'})
                except (sqlite3.Error, InvalidTag):
                    print('Private browser storage is unavailable.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Private browser storage is unavailable.'})
            if self.path in browser_paths:
                if not self.server.browser_jobs:
                    return self.send_json(503, {'error': 'Pip’s mock browser queue is not configured.'})
                if user not in self.server.browser_users:
                    return self.send_json(403, {'error': 'Pip’s mock browser queue is available to test accounts only.'})
                try:
                    if self.path == '/api/browser-jobs/create':
                        if data:
                            return self.send_json(400, {'error': 'Mock jobs do not accept user data.'})
                        try:
                            if not self.server.quota.allow(user):
                                return self.send_json(429, {'error': 'Daily Pip limit reached. Try again after midnight UTC.'})
                        except QuotaUnavailable:
                            print('Pip usage tracking is unavailable.', file=sys.stderr)
                            return self.send_json(503, {'error': 'Pip is temporarily unavailable.'})
                        job = self.server.browser_jobs.create(user)
                        if not job:
                            return self.send_json(429, {'error': 'A mock job is already active or the queue is full.'})
                        return self.send_json(202, job)
                    if self.path == '/api/browser-jobs/list':
                        if data:
                            return self.send_json(400, {'error': 'Invalid input.'})
                        return self.send_json(200, {'jobs': self.server.browser_jobs.list_for_user(user)})
                    if self.path == '/api/browser-jobs/dismiss':
                        job_id = data.get('id')
                        if set(data) != {'id'} or not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id):
                            return self.send_json(400, {'error': 'Invalid mock job.'})
                        if not self.server.browser_jobs.dismiss(user, job_id):
                            return self.send_json(409, {'error': 'Only your finished mock runs can be dismissed.'})
                        return self.send_json(200, {'dismissed': True})
                    job_id, approve = data.get('id'), data.get('approve')
                    if (set(data) != {'id', 'approve'} or not isinstance(job_id, str)
                            or not re.fullmatch(r'[0-9a-f]{32}', job_id) or not isinstance(approve, bool)):
                        return self.send_json(400, {'error': 'Invalid review decision.'})
                    if not self.server.browser_jobs.review(user, job_id, approve):
                        return self.send_json(409, {'error': 'This mock job is not awaiting your review.'})
                    return self.send_json(200, {'state': 'approved' if approve else 'rejected'})
                except sqlite3.Error:
                    print('Browser job storage is unavailable.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Browser job storage is unavailable.'})
            if self.path == '/api/features':
                return self.send_json(200, {
                    'account_deletion': bool(self.server.account_deletion and user in self.server.deletion_users),
                    'shared_mailbox': bool(self.server.shared and user in self.server.shared.allowed_users),
                    'connected_mail': bool(self.server.mail and user in self.server.mail.allowed_users),
                    'browser_queue': bool(self.server.browser_jobs and user in self.server.browser_users),
                    'private_browser': bool(self.server.private_browser_jobs and user in self.server.private_browser_users),
                    'private_takeover': bool(self.server.private_takeovers and self.server.private_browser_jobs
                                             and user in self.server.private_browser_users),
                    'weekly_search': bool(self.server.weekly_search and user in self.server.weekly_search.allowed_users),
                    'breach_monitoring': bool(self.server.breach_monitor and user in self.server.breach_monitor.allowed_users),
                })
            if self.path in breach_paths:
                monitor = self.server.breach_monitor
                if not monitor:
                    return self.send_json(503, {'error': 'Breach monitoring is not enabled.'})
                if user not in monitor.allowed_users:
                    return self.send_json(403, {'error': 'Breach monitoring is available to test accounts only.'})
                from followup_monitor import OwnershipUnavailable
                from shared_requests import SharedRequestError
                try:
                    if self.path == '/api/breach/list' and not data:
                        worker = self.server.breach_worker
                        return self.send_json(200, {
                            'addresses': monitor.status(user),
                            'worker_available': bool(worker and worker.thread and worker.thread.is_alive()
                                                     and worker.healthy),
                        })
                    if self.path == '/api/breach/start' and set(data) == {'email', 'consent'}:
                        worker = self.server.breach_worker
                        if not worker or not worker.thread or not worker.thread.is_alive() or not worker.healthy:
                            return self.send_json(503, {'error': 'Breach monitoring worker is unavailable.'})
                        identifier = monitor.start(user, data['email'], data['consent'])
                        return self.send_json(200, {'id': identifier, 'message': 'Verification email sent.'})
                    if self.path == '/api/breach/confirm' and set(data) == {'id', 'code'}:
                        monitor.confirm(user, data['id'], data['code'])
                        return self.send_json(200, {'message': 'Address verified; monitoring is scheduled.'})
                    if self.path == '/api/breach/remove' and set(data) == {'id'}:
                        monitor.remove(user, data['id'])
                        return self.send_json(200, {'message': 'Monitoring stopped and saved results deleted.'})
                    if self.path == '/api/breach/resolve' and set(data) == {'id', 'name', 'resolved'}:
                        monitor.resolve(user, data['id'], data['name'], data['resolved'])
                        return self.send_json(200, {'message': 'Review status updated.'})
                    raise ValueError('Invalid breach monitoring request.')
                except ValueError as exc:
                    return self.send_json(400, {'error': str(exc)})
                except SharedRequestError as exc:
                    return self.send_json(409, {'error': str(exc)})
                except (OwnershipUnavailable, sqlite3.Error, InvalidTag, OSError):
                    print('Breach monitoring failed; details omitted.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Breach monitoring is temporarily unavailable.'})
            if self.path in shared_paths:
                shared = self.server.shared
                if not shared:
                    return self.send_json(503, {'error': 'Pip’s shared mailbox is not enabled.'})
                if user not in shared.allowed_users:
                    return self.send_json(403, {'error': 'Pip’s shared mailbox is available to test accounts only.'})
                from followup_monitor import OwnershipUnavailable
                from shared_requests import SharedRequestError
                try:
                    if self.path == '/api/shared/profile/get':
                        return self.send_json(200, {'profile': shared.requests.get_profile(user)})
                    if self.path == '/api/shared/profile/save':
                        shared.save_profile(user, data.get('profile'), data.get('consent'))
                        return self.send_json(200, {'message': 'Matching profile saved.'})
                    if self.path == '/api/shared/profile/delete':
                        weekly = self.server.weekly_search
                        if weekly and user in weekly.allowed_users:
                            with weekly.user_lock(user):
                                shared.requests.delete_profile(user)
                        else:
                            shared.requests.delete_profile(user)
                        return self.send_json(200, {'message': 'Matching profile and any weekly searches deleted.'})
                    if self.path.startswith('/api/shared/weekly/'):
                        weekly = self.server.weekly_search
                        if not weekly or user not in weekly.allowed_users:
                            return self.send_json(503, {'error': 'Weekly searches are not enabled.'})
                        if self.path == '/api/shared/weekly/get':
                            if data:
                                raise ValueError('Invalid weekly search request.')
                            status = weekly.status(user)
                            monitor = self.server.weekly_monitor
                            status['worker_available'] = bool(monitor and monitor.thread and monitor.thread.is_alive()
                                                              and monitor.healthy)
                            return self.send_json(200, status)
                        if self.path == '/api/shared/weekly/disable':
                            if data:
                                raise ValueError('Invalid weekly search request.')
                            weekly.disable(user)
                            return self.send_json(200, {'message': 'Weekly searches and saved results deleted.'})
                        if set(data) != {'consent', 'profile'}:
                            raise ValueError('Invalid weekly search request.')
                        monitor = self.server.weekly_monitor
                        if not monitor or not monitor.thread or not monitor.thread.is_alive() or not monitor.healthy:
                            return self.send_json(503, {'error': 'Weekly search worker is unavailable.'})
                        weekly.enable(user, data['consent'], data['profile'])
                        return self.send_json(200, {'message': 'Weekly searches enabled.'})
                    if self.path == '/api/shared/list':
                        monitor = self.server.shared_monitor
                        ready = bool(monitor and monitor.thread and monitor.thread.is_alive() and monitor.healthy)
                        listing = self.server.shared_listing_monitor
                        listing_ready = bool(listing and listing.thread and listing.thread.is_alive() and listing.healthy)
                        return self.send_json(200, {'requests': shared.requests.list_for_user(user),
                                                    'monitor_available': ready, 'listing_monitor_available': listing_ready})
                    if self.path in ('/api/shared/prepare', '/api/shared/send'):
                        monitor = self.server.shared_monitor
                        listing = self.server.shared_listing_monitor
                        if (not monitor or not monitor.thread or not monitor.thread.is_alive() or not monitor.healthy
                                or not listing or not listing.thread or not listing.thread.is_alive() or not listing.healthy):
                            return self.send_json(503, {'error': 'Shared mailbox monitoring is unavailable. No request was sent.'})
                    if self.path == '/api/shared/prepare':
                        entry = self.server.get_shared_entry(self.server.project, self.server.key,
                                                             authorization[7:], data.get('checklist_id'))
                        if not entry:
                            return self.send_json(404, {'error': 'Checklist entry is unavailable.'})
                        return self.send_json(200, shared.prepare(user, entry, data))
                    request_id = data.get('id')
                    try:
                        if str(uuid.UUID(request_id)) != request_id:
                            raise ValueError()
                    except (ValueError, TypeError, AttributeError):
                        raise ValueError('Invalid request ID.') from None
                    if self.path == '/api/shared/reply':
                        if set(data) != {'id'}:
                            return self.send_json(400, {'error': 'Invalid reply request.'})
                        return self.send_json(200, {'replies': shared.replies(user, request_id)})
                    if self.path == '/api/shared/state-rejection':
                        if set(data) not in ({'id', 'confirm'}, {'id', 'confirm', 'state'}):
                            return self.send_json(400, {'error': 'Invalid rejection confirmation.'})
                        return self.send_json(200, {'routing': shared.record_state_rejection(
                            user, request_id, data['confirm'], data.get('state'))})
                    if self.path == '/api/shared/preview':
                        return self.send_json(200, {'draft': shared.requests.preview(user, request_id)})
                    if self.path == '/api/shared/cancel':
                        if not shared.requests.cancel(user, request_id):
                            return self.send_json(409, {'error': 'Request cannot be cancelled.'})
                        return self.send_json(200, {'message': 'Request cancelled.'})
                    shared.send_initial(user, request_id, data.get('confirm'), datetime.now(timezone.utc))
                    checklist_updated = False
                    try:
                        sent_request = shared.requests.get(user, request_id)
                        if sent_request and sent_request['state'] == 'waiting':
                            checklist_updated = mark_checklist_submitted(
                                self.server.project, self.server.key, authorization[7:], sent_request['checklist_id'])
                    except (AuthUnavailable, sqlite3.Error, ValueError):
                        pass
                    if checklist_updated:
                        return self.send_json(200, {
                            'message': 'Mailcow accepted the request. Delivery and removal are not confirmed.',
                            'checklist_updated': True,
                        })
                    print('Pip accepted a request but could not update its checklist status.', file=sys.stderr)
                    return self.send_json(200, {
                        'message': 'Mailcow accepted the request. Delivery and removal are not confirmed. '
                                   'The checklist was not updated; set its status to Submitted manually.',
                        'checklist_updated': False,
                    })
                except (ValueError, pipbot.PipError) as exc:
                    return self.send_json(400, {'error': str(exc)})
                except sqlite3.IntegrityError:
                    return self.send_json(409, {'error': 'This checklist entry already has a shared request.'})
                except SharedRequestError as exc:
                    return self.send_json(409, {'error': str(exc)})
                except (AuthUnavailable, OwnershipUnavailable, sqlite3.Error, InvalidTag, OSError):
                    print('Shared mailbox request failed; details omitted.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Pip’s shared mailbox is temporarily unavailable. Check request status before retrying.'})
            if self.path in mail_paths:
                if not self.server.mail:
                    return self.send_json(503, {'error': 'Mailbox connections are not enabled.'})
                if user not in self.server.mail.allowed_users:
                    return self.send_json(403, {'error': 'Mailbox connections are available to test accounts only.'})
                from mail_oauth import OAuthError
                try:
                    mail = self.server.mail
                    if self.path == '/api/mail/list':
                        return self.send_json(200, {'providers': list(mail.clients), 'mailboxes': mail.vault.list(user)})
                    if self.path == '/api/mail/recent':
                        return self.send_json(200, {'messages': mail.recent_sent(user, data.get('mailbox_id'))})
                    if self.path in ('/api/mail/link', '/api/mail/linked', '/api/mail/unlink', '/api/mail/check', '/api/mail/monitor'):
                        if not self.server.followups:
                            return self.send_json(503, {'error': 'Conversation links are not enabled.'})
                        if self.path == '/api/mail/linked':
                            monitor = self.server.monitor
                            available = bool(monitor and monitor.thread and monitor.thread.is_alive() and monitor.healthy)
                            return self.send_json(200, {'links': self.server.followups.list_for_user(user),
                                                        'monitor_available': available})
                        if self.path == '/api/mail/unlink':
                            link_id = data.get('id')
                            if not isinstance(link_id, str) or not re.fullmatch(r'[0-9a-f-]{36}', link_id):
                                raise ValueError('Invalid conversation link.')
                            if not self.server.followups.stop(user, link_id, replied=False):
                                return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                            return self.send_json(200, {'message': 'Conversation link cancelled.'})
                        if self.path == '/api/mail/check':
                            link_id = data.get('id')
                            if not isinstance(link_id, str) or not re.fullmatch(r'[0-9a-f-]{36}', link_id):
                                raise ValueError('Invalid conversation link.')
                            link = self.server.followups.get(user, link_id)
                            if not link or link['state'] != 'pending' or not link['sent_message_id']:
                                return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                            with mail.locked_mailbox(user, link['mailbox_id']):
                                with self.server.followups.lock:
                                    link = self.server.followups.get(user, link_id)
                                    if not link or link['state'] != 'pending':
                                        return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                                    if not self.server.verify_checklist(self.server.project, self.server.key,
                                                                        authorization[7:], link['checklist_id']):
                                        raise ValueError('Checklist entry is unavailable.')
                                    later = mail.check_conversation(user, link['mailbox_id'], link['conversation_id'],
                                                                    link['sent_message_id'])
                                    if later and not self.server.followups.stop(user, link_id, replied=True):
                                        return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                            return self.send_json(200, {'later_message': later})
                        if self.path == '/api/mail/monitor':
                            link_id, enabled = data.get('id'), data.get('enabled')
                            if not isinstance(link_id, str) or not re.fullmatch(r'[0-9a-f-]{36}', link_id):
                                raise ValueError('Invalid conversation link.')
                            if not isinstance(enabled, bool):
                                raise ValueError('Select a monitoring preference.')
                            if enabled:
                                monitor = self.server.monitor
                                if not monitor or not monitor.thread or not monitor.thread.is_alive() or not monitor.healthy:
                                    return self.send_json(503, {'error': 'Automatic monitoring is not available.'})
                                if data.get('consent') is not True:
                                    raise ValueError('Confirm your consent to automatic monitoring.')
                                link = self.server.followups.get(user, link_id)
                                if not link or link['state'] != 'pending':
                                    return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                                with mail.locked_mailbox(user, link['mailbox_id']):
                                    with self.server.followups.lock:
                                        if not self.server.verify_checklist(self.server.project, self.server.key,
                                                                            authorization[7:], link['checklist_id']):
                                            raise ValueError('Checklist entry is unavailable.')
                                        if not self.server.followups.set_monitoring(user, link_id, True):
                                            return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                            elif not self.server.followups.set_monitoring(user, link_id, False):
                                return self.send_json(409, {'error': 'Conversation link is no longer pending.'})
                            return self.send_json(200, {'monitor_enabled': enabled})
                        if data.get('consent') is not True:
                            raise ValueError('Confirm your choice before linking a conversation.')
                        if data.get('mode') != 'reminder':
                            raise ValueError('Only reminder links are available while follow-ups are being developed.')
                        checklist_id = data.get('checklist_id')
                        if not self.server.verify_checklist(self.server.project, self.server.key,
                                                            authorization[7:], checklist_id):
                            raise ValueError('Checklist entry is unavailable.')
                        message_id = data.get('message_id')
                        if not isinstance(message_id, str) or not message_id or len(message_id) > 1024:
                            raise ValueError('Select a sent message.')
                        mailbox_id = data.get('mailbox_id')
                        if not isinstance(mailbox_id, str) or len(mailbox_id) > 64:
                            raise ValueError('Select a mailbox.')
                        mailbox = mail.vault.get(user, mailbox_id)
                        if not mailbox or mailbox['provider'] not in mail.clients:
                            raise ValueError('Mailbox is not connected.')
                        with mail._lock(user, mailbox['provider']):
                            recent = mail.recent_sent(user, mailbox_id)
                            selected = [item for item in recent if item['id'] == message_id]
                            if len(selected) != 1:
                                raise ValueError('Selected message is unavailable. Refresh your sent messages.')
                            chosen = selected[0]
                            try:
                                sent_at = datetime.fromisoformat(chosen['sent_at'])
                                if sent_at.tzinfo is None or sent_at > datetime.now(timezone.utc):
                                    raise ValueError()
                            except (ValueError, TypeError):
                                raise ValueError('The selected message has an invalid sent date.') from None
                            try:
                                link_id = str(uuid.uuid4())
                                due = self.server.followups.create(
                                    id=link_id, user_id=user, checklist_id=checklist_id,
                                    mailbox_id=mailbox_id, conversation_id=chosen['conversation_id'],
                                    sent_message_id=message_id, mode='reminder', sent_at=sent_at)
                            except sqlite3.IntegrityError:
                                return self.send_json(409, {'error': 'This checklist entry already has a conversation link.'})
                        return self.send_json(200, {'id': link_id, 'due_at': due})
                    provider = data.get('provider')
                    if not isinstance(provider, str):
                        raise ValueError('Select a mailbox provider.')
                    if self.path == '/api/mail/start':
                        if data.get('consent') is not True:
                            raise ValueError('Confirm you agree to connect your mailbox.')
                        return self.send_json(200, mail.start(user, provider))
                    if self.path == '/api/mail/finish':
                        if provider not in mail.clients:
                            raise ValueError('That mailbox provider is not available.')
                        with mail._lock(user, provider):
                            old = [item['id'] for item in mail.vault.list(user) if item['provider'] == provider]
                            mail.finish(user, provider, data.get('state'), data.get('code'))
                            if self.server.followups:
                                for mailbox_id in old:
                                    self.server.followups.cancel_for_mailbox(user, mailbox_id)
                        return self.send_json(200, {'message': 'Mailbox connected.'})
                    if provider not in mail.clients:
                        raise ValueError('That mailbox provider is not available.')
                    with mail._lock(user, provider):
                        old = [item['id'] for item in mail.vault.list(user) if item['provider'] == provider]
                        revoked = mail.disconnect(user, provider)
                        if self.server.followups:
                            for mailbox_id in old:
                                self.server.followups.cancel_for_mailbox(user, mailbox_id)
                    return self.send_json(200, {'revoked': revoked})
                except ValueError as exc:
                    return self.send_json(400, {'error': str(exc)})
                except OAuthError:
                    return self.send_json(502, {'error': 'Mailbox provider request failed. Please reconnect or try again.'})
                except AuthUnavailable:
                    return self.send_json(503, {'error': 'Checklist service is temporarily unavailable.'})
                except (sqlite3.Error, InvalidTag, OSError):
                    print('Mailbox storage is unavailable; request details omitted.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Mailbox connections are temporarily unavailable.'})
            needs_ai = self.path == '/api/ask' or (self.path == '/api/email' and data.get('ai') is True)
            if needs_ai and not AI_SLOT.acquire(blocking=False):
                return self.send_json(429, {'error': 'Pip is busy; please wait.'})
            started = False
            try:
                try:
                    if not self.server.quota.allow(user):
                        return self.send_json(429, {'error': 'Daily Pip limit reached. Try again after midnight UTC.'})
                except QuotaUnavailable:
                    print('Pip usage tracking is unavailable.', file=sys.stderr)
                    return self.send_json(503, {'error': 'Pip is temporarily unavailable.'})
                if needs_ai:
                    if self.path == '/api/ask' and data.get('dashboard') is True:
                        return self.send_json(400, {'error': 'Dashboard context is not available in public Pip yet.'})
                    job_id = self.server.jobs.start(user, self.server, self.path, data)
                    if not job_id:
                        return self.send_json(429, {'error': 'Pip is busy; please wait.'})
                    started = True
                    return self.send_json(202, {'job': job_id})
                if self.path == '/api/search':
                    if data.get('provider') != 'tavily':
                        return self.send_json(400, {'error': 'Choose Tavily for public searches.'})
                    return self.search(data)
                if self.path == '/api/email':
                    return self.email(data)
                if data.get('dashboard') is True:
                    return self.send_json(400, {'error': 'Dashboard context is not available in public Pip yet.'})
                return self.ask(data)
            except pipbot.PipError as exc:
                return self.send_json(400, {'error': str(exc)})
            except Exception:
                print('Pip API encountered an internal error; request details omitted.', file=sys.stderr)
                return self.send_json(500, {'error': 'Pip could not complete the request.'})
            finally:
                if needs_ai and not started:
                    AI_SLOT.release()
        finally:
            if activity_user is not None:
                self.server.account_activity.leave(activity_user)
            SLOTS.release()


def main():
    preview.local_ai.MAX_PREDICT = 180
    key_file = os.environ.get('TAVILY_API_KEY_FILE')
    tavily_key = Path(key_file).read_text(encoding='utf-8').strip() if key_file else os.environ.get('TAVILY_API_KEY', '')
    quota_path = os.environ.get('PIP_QUOTA_DB')
    if not quota_path:
        raise ValueError('PIP_QUOTA_DB is required.')
    mail = None
    if os.environ.get('PRYVATE_MAIL_DB'):
        from mail_connect import MailConnections
        mail = MailConnections.from_environment(os.environ.get('PUBLIC_ORIGIN', ''))
    admin = None
    settings = [os.environ.get(name) for name in ('PRYVATE_ADMIN_ISSUER', 'PRYVATE_ADMIN_AUDIENCE', 'PRYVATE_ADMIN_EMAILS')]
    if any(settings):
        if not all(settings):
            raise ValueError('Admin issuer, audience and email allowlist must all be configured.')
        from admin_auth import AdminVerifier
        admin = AdminVerifier(settings[0], settings[1], settings[2].split(','))
    followups = None
    followup_path = os.environ.get('PRYVATE_FOLLOWUP_DB')
    if followup_path:
        if not Path(followup_path).is_file():
            raise ValueError('Configured follow-up database does not exist.')
        from followups import FollowUps
        followups = FollowUps(followup_path)
    browser_jobs_path = os.environ.get('PIP_BROWSER_JOBS_DB')
    worker_token = os.environ.get('PIP_WORKER_TOKEN')
    browser_users = {value.strip() for value in os.environ.get('PIP_BROWSER_TEST_USERS', '').split(',') if value.strip()}
    if bool(browser_jobs_path) != bool(worker_token) or (browser_jobs_path and not browser_users):
        raise ValueError('Browser job storage, worker token, and test-account allowlist must be configured together.')
    browser_jobs = BrowserJobs(browser_jobs_path) if browser_jobs_path else None
    private_path = os.environ.get('PIP_PRIVATE_BROWSER_DB')
    private_key_path = os.environ.get('PIP_PRIVATE_BROWSER_KEY_FILE')
    private_token_path = os.environ.get('PIP_PRIVATE_BROWSER_WORKER_TOKEN_FILE')
    private_users = {value.strip() for value in os.environ.get('PIP_PRIVATE_BROWSER_TEST_USERS', '').split(',')
                     if value.strip()}
    if any((private_path, private_key_path, private_token_path, private_users)) and not all(
            (private_path, private_key_path, private_token_path, private_users)):
        raise ValueError('Private browser storage, key, worker token, and test accounts must be configured together.')
    private_jobs, private_token = None, None
    if private_path:
        from mail_connect import _secret_file
        from private_browser_jobs import PrivateBrowserJobs
        if not Path(private_path).is_file():
            raise ValueError('The private browser database must already exist.')
        private_jobs = PrivateBrowserJobs(private_path, _secret_file(private_key_path))
        private_token = _secret_file(private_token_path).decode('utf-8').rstrip('\r\n')
    app = PublicServer(('127.0.0.1', 8766), Handler,
                       project=os.environ.get('SUPABASE_URL', ''),
                       key=os.environ.get('SUPABASE_PUBLISHABLE_KEY', ''),
                       origin=os.environ.get('PUBLIC_ORIGIN', ''),
                       tavily_key=tavily_key, quota=DailyQuota(quota_path), mail=mail,
                       admin=admin, followups=followups, browser_jobs=browser_jobs, worker_token=worker_token,
                       browser_users=browser_users, private_browser_jobs=private_jobs,
                       private_worker_token=private_token, private_browser_users=private_users)
    if os.environ.get('PRYVATE_DELETION_ENABLED') == '1':
        if (os.environ.get('PRYVATE_DELETION_SINGLE_INSTANCE') != '1'
                or os.environ.get('PRYVATE_DELETION_INVENTORY_CONFIRMED') != '1'):
            raise ValueError('Account deletion requires a single instance and a verified storage inventory.')
        secret_path = os.environ.get('PRYVATE_DELETION_KEY_FILE')
        journal_path = os.environ.get('PRYVATE_DELETION_JOURNAL')
        users = [value.strip() for value in os.environ.get('PRYVATE_DELETION_TEST_USERS', '').split(',') if value.strip()]
        if not secret_path or not journal_path or not users:
            raise ValueError('Account deletion requires a private administrator key, journal and test-account allowlist.')
        for user in users:
            if str(uuid.UUID(user)) != user:
                raise ValueError('Account deletion test accounts must be canonical UUIDs.')
        app.deletion_users = frozenset(users)
        import fcntl
        import stat
        from account_deletion import AccountDeletion, DeletionJournal, SupabaseAccountAdmin
        from mail_connect import _secret_file

        journal = DeletionJournal(journal_path)
        # Keep this descriptor open until process exit, including worker shutdown.
        deletion_lock = os.open(journal_path + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(deletion_lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Account deletion lock must be a private regular file.')
        fcntl.flock(deletion_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        admin = SupabaseAccountAdmin(app.project, _secret_file(secret_path).decode('utf-8').strip())
        app.account_activity.sealed.update(journal.pending())
        app.account_deletion = AccountDeletion(app, journal, admin)
    if os.environ.get('PIP_PRIVATE_BROWSER_TAKEOVER') == '1':
        if not private_jobs:
            raise ValueError('Browser takeover requires private browser jobs.')
        app.private_takeovers = Takeovers()
    monitor_dsn_path = os.environ.get('PRYVATE_MONITOR_DSN_FILE')
    ownership = None
    if monitor_dsn_path:
        if not mail or not followups:
            raise ValueError('Monitoring requires mailbox and follow-up storage.')
        from psycopg import Error as PostgresError, connect
        from followup_monitor import FollowUpMonitor
        from mail_connect import _secret_file
        from monitor_database import connection_options
        from monitor_cleanup import AccountCleanup
        from monitor_ownership import PostgresOwnership
        from monitor_worker import MonitorWorker
        dsn = _secret_file(monitor_dsn_path).decode('utf-8').strip()
        options = connection_options(dsn, app.project)
        ownership = PostgresOwnership(lambda: connect(**options), (PostgresError, OSError))
        with ownership.guard('00000000-0000-0000-0000-000000000000',
                             '00000000-0000-0000-0000-000000000000') as owned:
            if owned is not False:
                raise ValueError('Monitoring ownership guard failed its startup check.')
        with ownership.account('00000000-0000-0000-0000-000000000000') as exists:
            if exists is not False:
                raise ValueError('Monitoring account guard failed its startup check.')
        app.monitor = MonitorWorker(FollowUpMonitor(followups, mail, ownership.guard),
                                    cleanup=AccountCleanup(mail, followups, ownership))
        app.monitor.start()
    shared_path = os.environ.get('PRYVATE_SHARED_DB')
    if shared_path:
        if not ownership:
            raise ValueError('The shared mailbox requires the restricted ownership guard.')
        from mail_connect import _secret_file
        from monitor_worker import MonitorWorker
        from shared_inbox import find_responses
        from shared_requests import SharedRequests
        from shared_service import SharedService
        from shared_transport import send_message
        from shared_worker import SharedAccountCleanup, SharedListingWorker, SharedWorker, check_conversation
        import optout
        import recheck

        key_path = os.environ.get('PRYVATE_SHARED_KEY_FILE')
        password_path = os.environ.get('PRYVATE_SHARED_PASSWORD_FILE')
        if not key_path or not password_path or not Path(shared_path).is_file():
            raise ValueError('Existing private shared mailbox database, key and password files are required.')
        shared_key = _secret_file(key_path)
        password = _secret_file(password_path).decode('utf-8').rstrip('\r\n')
        if not password:
            raise ValueError('Shared mailbox password is required.')
        users = [value.strip() for value in os.environ.get('PRYVATE_SHARED_TEST_USERS', '').split(',') if value.strip()]
        requests = SharedRequests(shared_path, shared_key)
        send = lambda draft, message_id, reply_to: send_message(password, draft, message_id, reply_to)
        app.shared = SharedService(
            requests, users, ownership.guard, optout._build, send,
            account_guard=ownership.account,
            fetch_replies=lambda message_id, related_ids=(): find_responses(
                password, message_id, related_ids=related_ids, include_body=True,
            ),
        )
        check = lambda broker, message_id, followup_id: check_conversation(
            lambda identifier: find_responses(password, identifier, related_ids=(followup_id,) if followup_id else ()),
            None, broker, message_id)
        app.shared_monitor = MonitorWorker(SharedWorker(requests, users, ownership.guard, check, send),
                                           cleanup=SharedAccountCleanup(requests, ownership))
        app.shared_listing_monitor = MonitorWorker(SharedListingWorker(requests, users, ownership.guard,
                                                                        recheck.check_listing))
        app.shared_monitor.start()
        app.shared_listing_monitor.start()
    if os.environ.get('PRYVATE_WEEKLY_SEARCH_ENABLED') == '1':
        if not app.shared or not ownership or not tavily_key:
            raise ValueError('Weekly searches require the shared test service, account guard and Tavily key.')
        from monitor_worker import MonitorWorker
        from weekly_search import WeeklySearch

        def weekly_query(user, query):
            try:
                if not app.quota.allow(user):
                    raise pipbot.PipError('Daily search limit reached.')
                return pipbot.search_tavily(query, None, tavily_key)
            except QuotaUnavailable:
                raise pipbot.PipError('Usage tracking is unavailable.') from None

        app.weekly_search = WeeklySearch(requests, users, ownership.account, weekly_query)
        app.weekly_monitor = MonitorWorker(app.weekly_search)
        app.weekly_monitor.start()
    if os.environ.get('PRYVATE_BREACH_MONITOR_ENABLED') == '1':
        if not app.shared or not ownership:
            raise ValueError('Breach monitoring requires shared test storage and account verification.')
        from breach_monitor import BreachMonitor, lookup, send_verification
        from mail_connect import _secret_file
        from monitor_worker import MonitorWorker
        key_path = os.environ.get('PRYVATE_HIBP_KEY_FILE')
        if not key_path:
            raise ValueError('A HIBP API key file is required for breach monitoring.')
        hibp_key = _secret_file(key_path).decode('utf-8').strip()
        if not re.fullmatch(r'[0-9a-fA-F]{32}', hibp_key):
            raise ValueError('The HIBP API key must be 32 hexadecimal characters.')
        app.breach_monitor = BreachMonitor(requests, users, ownership.account,
                                           lambda email, code: send_verification(password, email, code),
                                           lambda email: lookup(hibp_key, email))
        app.breach_worker = MonitorWorker(app.breach_monitor, interval=60, max_batches=1)
        app.breach_worker.start()
    print('Public Pip API listening on 127.0.0.1:8766.', flush=True)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.breach_worker:
            app.breach_worker.stop(timeout=45)
        if app.weekly_monitor:
            app.weekly_monitor.stop(timeout=45)
        if app.shared_listing_monitor:
            app.shared_listing_monitor.stop(timeout=40)
        if app.shared_monitor:
            app.shared_monitor.stop(timeout=60)
        if app.monitor:
            app.monitor.stop(timeout=40)
        app.server_close()


if __name__ == '__main__':
    main()
