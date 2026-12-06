"""Opt-in breach checks for verified email addresses."""

import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener

import pipbot
from cryptography.exceptions import InvalidTag

from followup_monitor import OwnershipUnavailable
from shared_inbox import MAIL_HOST, MAIL_USER
from shared_requests import SharedRequestError, _time, _uuid
from shared_transport import LocalSMTP, SMTP_PORT

MAX_RESPONSE = 1_000_000
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}\Z")


def email_address(value):
    if not isinstance(value, str):
        raise ValueError('Enter a valid email address.')
    value = value.strip().lower()
    if len(value) > 254 or not EMAIL.fullmatch(value) or '..' in value:
        raise ValueError('Enter a valid email address.')
    return value


def send_verification(password, email, code, *, smtp_factory=LocalSMTP):
    email = email_address(email)
    if not isinstance(password, str) or not password or not re.fullmatch(r'\d{8}', code):
        raise ValueError('Verification email is unavailable.')
    message = EmailMessage()
    message['From'] = MAIL_USER
    message['To'] = email
    message['Subject'] = 'Pryvate breach monitoring verification'
    message.set_content(f'Your verification code is {code}. It expires in 15 minutes. '
                        'If you did not request it, ignore this message.\n')
    with smtp_factory(MAIL_HOST, SMTP_PORT, timeout=20, context=ssl.create_default_context()) as smtp:
        smtp.login(MAIL_USER, password)
        if smtp.send_message(message, from_addr=MAIL_USER, to_addrs=[email]):
            raise smtplib.SMTPException('Verification email was not accepted.')


def lookup(key, email, *, opener=None):
    email = email_address(email)
    if not isinstance(key, str) or not re.fullmatch(r'[0-9a-fA-F]{32}', key):
        raise ValueError('HIBP API key is invalid.')
    request = Request('https://haveibeenpwned.com/api/v3/breachedAccount/' + quote(email, safe='')
                      + '?truncateResponse=false', headers={
                          'hibp-api-key': key, 'User-Agent': 'Pryvate breach monitoring',
                          'Accept': 'application/json',
                      })
    opener = opener or build_opener(pipbot.NoRedirect())
    try:
        with opener.open(request, timeout=20) as response:
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise SharedRequestError('Breach data exceeded the size limit.')
            result = json.loads(data)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 404:
            return []
        raise SharedRequestError('Breach lookup is unavailable.') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise SharedRequestError('Breach lookup is unavailable.') from None
    if not isinstance(result, list) or len(result) > 1000:
        raise SharedRequestError('Breach provider returned invalid data.')
    breaches = []
    for item in result:
        if not isinstance(item, dict):
            raise SharedRequestError('Breach provider returned invalid data.')
        name, title, domain, date = (item.get(k, '') for k in ('Name', 'Title', 'Domain', 'BreachDate'))
        classes = item.get('DataClasses', [])
        if (not all(isinstance(v, str) and len(v) <= 255 for v in (name, title, domain, date))
                or not name or not isinstance(classes, list) or len(classes) > 100
                or not all(isinstance(v, str) and len(v) <= 100 for v in classes)):
            raise SharedRequestError('Breach provider returned invalid data.')
        breaches.append({'name': name, 'title': title or name, 'domain': domain,
                         'date': date, 'data_classes': classes})
    return breaches


class BreachMonitor:
    def __init__(self, requests, allowed_users, account_guard, send_code, search, *, clock=None):
        if not allowed_users or not all(callable(fn) for fn in (account_guard, send_code, search)):
            raise ValueError('Breach monitoring requires a test allowlist and account verification.')
        self.requests = requests
        self.allowed_users = frozenset(allowed_users)
        self.account_guard, self.send_code, self.search = account_guard, send_code, search
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.locks = {user: threading.RLock() for user in self.allowed_users}
        self.cursor = ''

    def _cipher(self, user, identifier, payload):
        nonce = os.urandom(12)
        aad = json.dumps(['breach-monitor', user, identifier], separators=(',', ':')).encode()
        return nonce + self.requests.cipher.encrypt(nonce, json.dumps(payload).encode(), aad)

    def _plain(self, user, identifier, blob):
        aad = json.dumps(['breach-monitor', user, identifier], separators=(',', ':')).encode()
        return json.loads(self.requests.cipher.decrypt(blob[:12], blob[12:], aad))

    def _rows(self, db, user):
        return db.execute('SELECT id, payload, next_at, last_at, status FROM breach_addresses WHERE user_id = ?',
                          (user,)).fetchall()

    def start(self, user, email, consent):
        _uuid(user)
        email = email_address(email)
        if user not in self.allowed_users or consent is not True:
            raise ValueError('Explicit consent and an enabled test account are required.')
        now = self.clock()
        with self.locks[user], self.account_guard(user) as exists:
            if exists is not True:
                raise SharedRequestError('Account verification is unavailable.')
            with closing(sqlite3.connect(self.requests.path)) as db:
                rows = self._rows(db, user)
                if len(rows) >= 5:
                    raise ValueError('Remove an address before adding another; the limit is five.')
                if any(self._plain(user, row[0], row[1])['email'] == email for row in rows):
                    raise ValueError('That address is already being verified or monitored.')
                limit = db.execute('SELECT window_start, count, last_sent FROM breach_verification_limits '
                                   'WHERE user_id = ?', (user,)).fetchone()
                if limit and now - datetime.fromisoformat(limit[2]) < timedelta(minutes=1):
                    raise ValueError('Wait one minute before sending another verification email.')
                count = limit[1] if limit and now - datetime.fromisoformat(limit[0]) < timedelta(hours=1) else 0
                if count >= 5:
                    raise ValueError('Too many verification emails. Try again later.')
                window = limit[0] if count else _time(now)
                identifier = str(uuid.uuid4())
                code = f'{secrets.randbelow(100_000_000):08d}'
                payload = {'email': email, 'code': code, 'expires': _time(now + timedelta(minutes=15)),
                           'attempts': 0, 'breaches': [], 'resolved': []}
                db.execute('PRAGMA secure_delete = ON')
                db.execute('INSERT INTO breach_addresses VALUES (?, ?, ?, NULL, NULL, ?)',
                           (identifier, user, self._cipher(user, identifier, payload), 'pending'))
                db.execute('INSERT OR REPLACE INTO breach_verification_limits VALUES (?, ?, ?, ?)',
                           (user, window, count + 1, _time(now)))
                db.commit()
            try:
                self.send_code(email, code)
            except (OSError, smtplib.SMTPException):
                raise SharedRequestError('Verification email delivery is uncertain. Remove the address and try again later.') from None
            return identifier

    def confirm(self, user, identifier, code):
        _uuid(user); _uuid(identifier)
        if not isinstance(code, str) or not re.fullmatch(r'\d{8}', code):
            raise ValueError('Enter the eight-digit verification code.')
        with self.locks[user], self.account_guard(user) as exists, closing(sqlite3.connect(self.requests.path)) as db:
            if exists is not True:
                raise SharedRequestError('Account verification is unavailable.')
            row = db.execute('SELECT payload, status FROM breach_addresses WHERE id=? AND user_id=?',
                             (identifier, user)).fetchone()
            if not row or row[1] != 'pending':
                raise SharedRequestError('No verification is pending for that address.')
            payload = self._plain(user, identifier, row[0])
            if self.clock() >= datetime.fromisoformat(payload['expires']) or payload['attempts'] >= 5:
                raise SharedRequestError('The verification code expired. Remove the address and start again.')
            if not hmac.compare_digest(code, payload['code']):
                payload['attempts'] += 1
                db.execute('UPDATE breach_addresses SET payload=? WHERE id=? AND user_id=?',
                           (self._cipher(user, identifier, payload), identifier, user))
                db.commit()
                raise ValueError('Verification code is incorrect.')
            del payload['code'], payload['expires'], payload['attempts']
            db.execute('UPDATE breach_addresses SET payload=?, status=?, next_at=? WHERE id=? AND user_id=?',
                       (self._cipher(user, identifier, payload), 'scheduled', _time(self.clock()), identifier, user))
            db.commit()

    def status(self, user):
        _uuid(user)
        with self.locks[user], closing(sqlite3.connect(self.requests.path)) as db:
            result = []
            for identifier, blob, next_at, last_at, status in self._rows(db, user):
                payload = self._plain(user, identifier, blob)
                result.append({'id': identifier, 'email': payload['email'], 'status': status,
                               'next_at': next_at, 'last_at': last_at,
                               'breaches': [dict(b, resolved=b['name'] in payload['resolved'])
                                            for b in payload['breaches']]})
            return result

    def remove(self, user, identifier):
        _uuid(user); _uuid(identifier)
        with self.locks[user], closing(sqlite3.connect(self.requests.path)) as db:
            db.execute('PRAGMA secure_delete = ON')
            changed = db.execute('DELETE FROM breach_addresses WHERE user_id=? AND id=?', (user, identifier))
            db.commit()
            if changed.rowcount != 1:
                raise SharedRequestError('No monitored address found.')

    def resolve(self, user, identifier, name, resolved):
        _uuid(user); _uuid(identifier)
        if not isinstance(name, str) or not name or not isinstance(resolved, bool):
            raise ValueError('Invalid breach status.')
        with self.locks[user], closing(sqlite3.connect(self.requests.path)) as db:
            row = db.execute('SELECT payload FROM breach_addresses WHERE user_id=? AND id=? AND status != ?',
                             (user, identifier, 'pending')).fetchone()
            if not row:
                raise SharedRequestError('No monitored address found.')
            payload = self._plain(user, identifier, row[0])
            if name not in {breach['name'] for breach in payload['breaches']}:
                raise ValueError('That breach is not in the latest results.')
            saved = set(payload['resolved'])
            saved.add(name) if resolved else saved.discard(name)
            payload['resolved'] = sorted(saved)
            db.execute('UPDATE breach_addresses SET payload=? WHERE user_id=? AND id=?',
                       (self._cipher(user, identifier, payload), user, identifier))
            db.commit()

    def run_once(self):
        now = self.clock()
        with closing(sqlite3.connect(self.requests.path)) as db:
            row = db.execute("SELECT id, user_id FROM breach_addresses WHERE id > ? AND next_at <= ? "
                             "ORDER BY id LIMIT 1", (self.cursor, _time(now))).fetchone()
        if not row:
            self.cursor = ''
            return {'checked': 0, 'unavailable': 0}
        identifier, user = row
        self.cursor = identifier
        if user not in self.allowed_users:
            with closing(sqlite3.connect(self.requests.path)) as db:
                db.execute('PRAGMA secure_delete = ON')
                db.execute('DELETE FROM breach_addresses WHERE id=? AND user_id=?', (identifier, user))
                db.commit()
            return {'checked': 0, 'unavailable': 0}
        with self.locks[user]:
            try:
                with self.account_guard(user) as exists, closing(sqlite3.connect(self.requests.path)) as db:
                    if exists is False:
                        db.execute('PRAGMA secure_delete = ON')
                        db.execute('DELETE FROM breach_addresses WHERE user_id=?', (user,))
                        db.execute('DELETE FROM breach_verification_limits WHERE user_id=?', (user,))
                        db.commit()
                        return {'checked': 0, 'unavailable': 0}
                    if exists is not True:
                        raise OwnershipUnavailable('Account verification is unavailable.')
                    row = db.execute('SELECT payload FROM breach_addresses WHERE id=? AND user_id=? AND next_at <= ?',
                                     (identifier, user, _time(now))).fetchone()
                    if not row:
                        return {'checked': 0, 'unavailable': 0}
                    payload = self._plain(user, identifier, row[0])
                    db.execute("UPDATE breach_addresses SET next_at=?, last_at=?, status='interrupted' WHERE id=?",
                               (_time(now + timedelta(days=7)), _time(now), identifier))
                    db.commit()
                    try:
                        payload['breaches'] = self.search(payload['email'])
                        if not isinstance(payload['breaches'], list):
                            raise SharedRequestError('Invalid breach result.')
                        status = 'complete'
                    except (SharedRequestError, OSError, ValueError):
                        status = 'failed'
                    db.execute('UPDATE breach_addresses SET payload=?, status=? WHERE id=? AND user_id=?',
                               (self._cipher(user, identifier, payload), status, identifier, user))
                    db.commit()
                    return {'checked': 1, 'unavailable': int(status == 'failed')}
            except (OwnershipUnavailable, sqlite3.Error, InvalidTag, ValueError):
                return {'checked': 0, 'unavailable': 1}
