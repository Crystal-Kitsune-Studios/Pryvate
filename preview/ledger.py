"""Local record of opt-out requests Pip sent, so listings can be rechecked later.

Stores broker, name, place, listing URL, timestamps and check results in
~/.pip/requests.json (directory 0700, file 0600). No message bodies, no passwords.
"""
import json, os, secrets, tempfile, threading
from datetime import datetime, timedelta, timezone
from pathlib import Path


class LedgerError(Exception): pass


def now_iso(): return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse(ts): return datetime.fromisoformat(ts)


def manual_state(e, now=None):
    now = now or datetime.now(timezone.utc)
    st = e.get('status')
    if st == 'todo': return 'not started'
    if st == 'reappeared': return 'reappeared'
    if st == 'submitted':
        return 'verify removal' if now - _parse(e['updated_at']) >= timedelta(days=3) else 'submitted'
    if st == 'removed':
        due = _parse(e['updated_at']) + timedelta(days=e.get('recheck_days', 90))
        return 'recheck due' if now >= due else 'removed'
    return 'unclear'


# action -> (statuses it may start from, resulting status)
MANUAL_ACTIONS = {
    'submitted': (('todo', 'reappeared'), 'submitted'),
    'removed': (('submitted', 'removed'), 'removed'),
    'still_removed': (('removed',), 'removed'),
    'reappeared': (('submitted', 'removed'), 'reappeared'),
    'restart': (('reappeared',), 'todo'),
}


def state_of(entry):
    checks = entry.get('checks', [])
    if not checks: return 'waiting'
    last = checks[-1]['result']
    if last == 'gone': return 'looks removed'
    if last == 'live': return 'reappeared' if any(c['result'] == 'gone' for c in checks[:-1]) else 'still live'
    return 'unclear'


class Ledger:
    def __init__(self, directory=None):
        self.dir = Path(directory or os.environ.get('PIP_DATA_DIR') or Path.home() / '.pip')
        self.path = self.dir / 'requests.json'
        self.lock = threading.Lock()

    def _load(self):
        try: data = json.loads(self.path.read_text('utf-8'))
        except FileNotFoundError: return []
        except (OSError, ValueError): raise LedgerError('The request log could not be read.') from None
        if not isinstance(data, list): raise LedgerError('The request log is not in the expected format.')
        return data

    def _save(self, items):
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix='.req-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f: json.dump(items, f, indent=1)
            os.chmod(tmp, 0o600); os.replace(tmp, self.path)
        except BaseException:
            try: os.unlink(tmp)
            except OSError: pass
            raise

    def add(self, meta, status):
        with self.lock:
            items = self._load()
            entry = {'id': secrets.token_hex(4), 'broker': meta['broker'], 'name': meta['name'],
                     'place': meta['place'], 'listing': meta['listing'], 'sent_at': now_iso(),
                     'status': status, 'checks': []}
            items.append(entry); self._save(items)
            return entry

    def add_manual(self, meta):
        with self.lock:
            items = self._load(); now = now_iso()
            entry = {'id': secrets.token_hex(4), 'kind': 'manual', 'status': 'todo', 'created_at': now,
                     'updated_at': now, 'events': [], **meta}
            items.append(entry); self._save(items)
            return entry

    def act_manual(self, entry_id, action):
        if action not in MANUAL_ACTIONS: raise LedgerError('Unknown action.')
        allowed, result = MANUAL_ACTIONS[action]
        with self.lock:
            items = self._load()
            for e in items:
                if e.get('id') == entry_id and e.get('kind') == 'manual':
                    if e['status'] not in allowed: raise LedgerError('That step is not available right now.')
                    e['status'] = result; e['updated_at'] = now_iso()
                    e['events'] = (e.get('events', []) + [{'at': e['updated_at'], 'action': action}])[-30:]
                    self._save(items); return e
        raise LedgerError('No such entry.')

    def entries(self):
        with self.lock: return self._load()

    def record_check(self, entry_id, result, note=''):
        with self.lock:
            items = self._load()
            for e in items:
                if e.get('id') == entry_id:
                    e.setdefault('checks', []).append({'at': now_iso(), 'result': result, 'note': note[:200]})
                    e['checks'] = e['checks'][-30:]
                    self._save(items); return e
        raise LedgerError('No such request.')

    def summaries(self):
        out = []
        for e in self.entries():
            if e.get('kind') == 'manual':
                out.append({'kind': 'manual', 'id': e['id'], 'broker': e['broker'], 'broker_name': e['broker_name'],
                            'name': e['name'], 'place': e.get('place', ''), 'listing': e.get('listing', ''),
                            'optout_url': e['optout_url'], 'status': e['status'], 'state': manual_state(e),
                            'updated_at': e['updated_at'], 'created_at': e['created_at']})
                continue
            checks = e.get('checks', [])
            out.append({'kind': 'email', 'id': e['id'], 'broker': e['broker'], 'name': e['name'], 'place': e.get('place', ''),
                        'listing': e['listing'], 'sent_at': e['sent_at'], 'status': e['status'],
                        'state': state_of(e), 'last_check': checks[-1]['at'] if checks else None,
                        'last_note': checks[-1].get('note', '') if checks else ''})
        return out[::-1]
