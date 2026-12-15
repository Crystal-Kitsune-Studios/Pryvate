"""Short-lived, owner-scoped state for an experimental browser handoff."""
import base64
import binascii
import secrets
import threading
import time


class Takeovers:
    MAX_SESSIONS = 20
    MAX_IMAGE = 350_000
    LIFETIME = 300

    def __init__(self):
        self.lock = threading.Condition()
        self.sessions = {}

    def _expire(self):
        now = time.monotonic()
        expired = False
        for job_id, session in list(self.sessions.items()):
            if now >= session['expires']:
                del self.sessions[job_id]
                expired = True
        if expired:
            self.lock.notify_all()

    def publish(self, job_id, owner, image, reason):
        if reason not in ('blocked', 'challenge'):
            raise ValueError('Invalid takeover reason.')
        if not isinstance(image, str) or len(image) > (self.MAX_IMAGE * 4 // 3 + 8):
            raise ValueError('Invalid takeover image.')
        try:
            data = base64.b64decode(image, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('Invalid takeover image.') from None
        if len(data) > self.MAX_IMAGE or not data.startswith(b'\xff\xd8\xff'):
            raise ValueError('Invalid takeover image.')
        with self.lock:
            self._expire()
            session = self.sessions.get(job_id)
            if session is None:
                if len(self.sessions) >= self.MAX_SESSIONS:
                    return None
                session = {'owner': owner, 'id': secrets.token_hex(16),
                           'expires': time.monotonic() + self.LIFETIME,
                           'sequence': 0, 'action': None, 'consumed': False}
                self.sessions[job_id] = session
                timer = threading.Timer(self.LIFETIME, self.close, args=(job_id, session['id']))
                timer.daemon = True
                timer.start()
            if session['owner'] != owner or session['action'] is not None:
                return None
            session['sequence'] += 1
            session['consumed'] = False
            session['image'] = image
            session['reason'] = reason
            self.lock.notify_all()
            return session['id'], session['sequence']

    def view(self, job_id, owner):
        with self.lock:
            self._expire()
            session = self.sessions.get(job_id)
            if not session or session['owner'] != owner:
                return None
            return {key: session[key] for key in ('id', 'sequence', 'image', 'reason')}

    def act(self, job_id, owner, session_id, sequence, action):
        if not isinstance(action, dict):
            raise ValueError('Invalid takeover action.')
        kind = action.get('type')
        if kind == 'click':
            if (set(action) != {'type', 'x', 'y'}
                    or type(action['x']) is not int or type(action['y']) is not int
                    or not 0 <= action['x'] < 1024 or not 0 <= action['y'] < 768):
                raise ValueError('Invalid takeover action.')
        elif kind == 'scroll':
            if set(action) != {'type', 'direction'} or action['direction'] not in ('up', 'down'):
                raise ValueError('Invalid takeover action.')
        elif kind == 'text':
            if (set(action) != {'type', 'text'} or not isinstance(action['text'], str)
                    or not 1 <= len(action['text']) <= 128
                    or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
                           for char in action['text'])):
                raise ValueError('Invalid takeover action.')
        elif kind == 'key':
            if set(action) != {'type', 'key'} or action['key'] not in ('Tab', 'Backspace', 'Enter', 'Escape'):
                raise ValueError('Invalid takeover action.')
        elif kind not in ('continue', 'cancel', 'refresh') or set(action) != {'type'}:
            raise ValueError('Invalid takeover action.')
        if type(sequence) is not int:
            raise ValueError('Invalid takeover sequence.')
        with self.lock:
            self._expire()
            session = self.sessions.get(job_id)
            if (not session or session['owner'] != owner or session['id'] != session_id
                    or session['sequence'] != sequence or session['consumed']
                    or session['action'] is not None):
                return False
            session['action'] = action.copy()
            self.lock.notify_all()
            return True

    def wait(self, job_id, session_id, sequence, timeout=20):
        deadline = time.monotonic() + timeout
        with self.lock:
            while True:
                self._expire()
                session = self.sessions.get(job_id)
                if not session or session['id'] != session_id or session['sequence'] != sequence:
                    return {'type': 'cancel'}
                if session['action'] is not None:
                    action = session['action']
                    session['action'] = None
                    session['consumed'] = True
                    return action
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.lock.wait(remaining)

    def close(self, job_id, session_id=None):
        with self.lock:
            session = self.sessions.get(job_id)
            if session and (session_id is None or session['id'] == session_id):
                del self.sessions[job_id]
                self.lock.notify_all()

    def delete_for_user(self, owner):
        with self.lock:
            for job_id in [key for key, session in self.sessions.items() if session['owner'] == owner]:
                del self.sessions[job_id]
            self.lock.notify_all()
