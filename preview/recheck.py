#!/usr/bin/env python3
"""Recheck listings Pip asked brokers to remove. Safe to run from a timer.

Fetches only HTTPS person-listing URLs on broker hosts that Pip itself recorded.
A page that loads is reported as 'live', a 404/410 as 'gone'. Brokers may block bots
or show a 200 page for removed records, so treat results as a hint and open the link.
"""
import argparse, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
import ledger, optout, pipbot

TIMEOUT = 15
MIN_GAP = timedelta(hours=1)
FIRST_CHECK = timedelta(days=3)
INTERVAL = timedelta(days=7)
UA = 'Mozilla/5.0 (compatible; PipListingCheck/1.0; personal use)'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None


def check_listing(url, broker_id='whitepages'):
    """Return (result, note). Never follows redirects; refuses anything but a valid listing URL."""
    broker = optout.EMAIL_BROKERS.get(broker_id)
    if broker is None: return 'unknown', 'Broker not supported for rechecks.'
    try: url = optout.clean_listing_url(url, broker)
    except pipbot.PipError: return 'unknown', 'Stored URL is not a valid listing URL.'
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
            return 'live', f'HTTP {r.status}: page loads.'
    except urllib.error.HTTPError as e:
        if e.code in (404, 410): return 'gone', f'HTTP {e.code}: page not found.'
        if 300 <= e.code < 400: return 'unknown', f'HTTP {e.code}: redirected, open the link to see where.'
        if e.code in (403, 429): return 'unknown', f'HTTP {e.code}: broker blocked the check.'
        return 'unknown', f'HTTP {e.code}.'
    except (OSError, ValueError):
        return 'unknown', 'Could not reach the broker.'


def parse(ts): return datetime.fromisoformat(ts)


def is_due(entry, now=None):
    now = now or datetime.now(timezone.utc)
    if entry.get('status') not in ('sent', 'uncertain'): return False
    checks = entry.get('checks', [])
    if not checks: return now - parse(entry['sent_at']) >= FIRST_CHECK
    return now - parse(checks[-1]['at']) >= INTERVAL


def can_check_now(entry, now=None):
    now = now or datetime.now(timezone.utc)
    checks = entry.get('checks', [])
    return not checks or now - parse(checks[-1]['at']) >= MIN_GAP


def run(led, force=False, only=None, now=None, check=check_listing):
    """Check due entries (or all, if force). Returns the entries that were checked."""
    done = []
    for e in led.entries():
        if e.get('kind') == 'manual' or e.get('status') not in ('sent', 'uncertain'): continue  # form-based brokers are never fetched
        if only and e['id'] not in only: continue
        if not (is_due(e, now) or force) or not can_check_now(e, now): continue
        result, note = check(e['listing'], e['broker'])
        done.append(led.record_check(e['id'], result, note))
    return done


def main(argv=None):
    p = argparse.ArgumentParser(description='Recheck listings Pip asked brokers to remove.')
    p.add_argument('--force', action='store_true', help='Check every request now (at most once an hour each)')
    p.add_argument('--list', action='store_true', help='Show the request log without checking')
    args = p.parse_args(argv)
    led = ledger.Ledger()
    try:
        if args.list: items = led.summaries()
        else: run(led, force=args.force); items = led.summaries()
    except ledger.LedgerError as e:
        print(f'Pip: {e}', file=sys.stderr); return 1
    if not items: print('No requests logged yet.'); return 0
    for s in items:
        print(f"{s['id']}  {s['broker']:<10} sent {s['sent_at'][:10]}  {s['state']:<13} {s['listing']}")
    if any(s['state'] == 'reappeared' for s in items):
        print('\nA removed listing is back. Open Pip and use "Request again" on it.', file=sys.stderr); return 2
    return 0


if __name__ == '__main__': sys.exit(main())
