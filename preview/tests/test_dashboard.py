import json, os, stat, tempfile, unittest, urllib.error
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock
import inbox, ledger, optout, pipbot, recheck

VALID = {'name': 'Jane Example', 'place': 'Illinois', 'listing': 'https://www.whitepages.com/name/Jane-Example/Chicago-IL?t=1',
         'verified': True, 'authorized': True}
META = {'broker': 'whitepages', 'name': 'Jane Example', 'place': 'Illinois',
        'listing': 'https://www.whitepages.com/name/Jane-Example/Chicago-IL'}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.led = ledger.Ledger(os.path.join(self.tmp.name, 'pip'))
    def tearDown(self): self.tmp.cleanup()

    def test_private_permissions_and_no_secrets(self):
        self.led.add(META, 'sent')
        self.assertEqual(stat.S_IMODE(self.led.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.led.dir.stat().st_mode), 0o700)
        self.assertNotIn('body', self.led.path.read_text())

    def test_state_transitions(self):
        e = self.led.add(META, 'sent'); self.assertEqual(self.led.summaries()[0]['state'], 'waiting')
        self.led.record_check(e['id'], 'live'); self.assertEqual(self.led.summaries()[0]['state'], 'still live')
        self.led.record_check(e['id'], 'gone'); self.assertEqual(self.led.summaries()[0]['state'], 'looks removed')
        self.led.record_check(e['id'], 'live'); self.assertEqual(self.led.summaries()[0]['state'], 'reappeared')
        self.led.record_check(e['id'], 'unknown'); self.assertEqual(self.led.summaries()[0]['state'], 'unclear')

    def test_corrupt_file_is_not_overwritten(self):
        self.led.dir.mkdir(parents=True); self.led.path.write_text('{oops')
        with self.assertRaises(ledger.LedgerError): self.led.add(META, 'sent')
        self.assertEqual(self.led.path.read_text(), '{oops')

    @patch('optout.deliver', return_value=None)
    def test_send_records_but_preview_does_not(self, _):
        r = optout.Requests('pw', self.led); p = r.prepare(VALID)
        self.assertEqual(self.led.entries(), [])
        r.send({'token': p['token'], 'confirm': True})
        e = self.led.entries()[0]
        self.assertEqual((e['broker'], e['status'], e['listing']), ('whitepages', 'sent', META['listing']))

    @patch('optout.deliver', return_value='Mail delivery failed.')
    def test_failed_send_not_recorded(self, _):
        r = optout.Requests('pw', self.led); p = r.prepare(VALID)
        with self.assertRaises(pipbot.PipError): r.send({'token': p['token'], 'confirm': True})
        self.assertEqual(self.led.entries(), [])

    @patch('optout.deliver', return_value=optout.UNCERTAIN)
    def test_uncertain_send_recorded(self, _):
        r = optout.Requests('pw', self.led); p = r.prepare(VALID)
        with self.assertRaises(pipbot.PipError): r.send({'token': p['token'], 'confirm': True})
        self.assertEqual(self.led.entries()[0]['status'], 'uncertain')


class RecheckTests(unittest.TestCase):
    def test_classification_and_no_redirects(self):
        def http(code): return urllib.error.HTTPError('u', code, 'm', {}, None)
        for code, want in ((404, 'gone'), (410, 'gone'), (403, 'unknown'), (302, 'unknown'), (500, 'unknown')):
            with patch('urllib.request.OpenerDirector.open', side_effect=http(code)):
                self.assertEqual(recheck.check_listing(META['listing'])[0], want)
        ok = MagicMock(); ok.__enter__.return_value.status = 200
        with patch('urllib.request.OpenerDirector.open', return_value=ok):
            self.assertEqual(recheck.check_listing(META['listing'])[0], 'live')
        with patch('urllib.request.OpenerDirector.open', side_effect=OSError()):
            self.assertEqual(recheck.check_listing(META['listing'])[0], 'unknown')

    def test_refuses_to_fetch_other_hosts(self):
        with patch('urllib.request.OpenerDirector.open') as op:
            for url in ('https://evil.example/name/a/b', 'http://www.whitepages.com/name/a/b', 'https://www.whitepages.com/'):
                self.assertEqual(recheck.check_listing(url)[0], 'unknown')
            self.assertEqual(recheck.check_listing(META['listing'], 'spokeo')[0], 'unknown')
            op.assert_not_called()

    def test_schedule(self):
        now = datetime.now(timezone.utc); iso = lambda d: (now - d).replace(microsecond=0).isoformat()
        e = {'status': 'sent', 'sent_at': iso(timedelta(days=1)), 'checks': []}
        self.assertFalse(recheck.is_due(e, now))
        e['sent_at'] = iso(timedelta(days=4)); self.assertTrue(recheck.is_due(e, now))
        e['checks'] = [{'at': iso(timedelta(days=2)), 'result': 'gone'}]; self.assertFalse(recheck.is_due(e, now))
        e['checks'] = [{'at': iso(timedelta(days=8)), 'result': 'gone'}]; self.assertTrue(recheck.is_due(e, now))
        e['status'] = 'failed'; self.assertFalse(recheck.is_due(e, now))
        e['status'] = 'sent'; e['checks'] = [{'at': iso(timedelta(minutes=5)), 'result': 'live'}]
        self.assertFalse(recheck.can_check_now(e, now))

    def test_run_records_results_and_respects_min_gap(self):
        with tempfile.TemporaryDirectory() as d:
            led = ledger.Ledger(d); led.add(META, 'sent')
            done = recheck.run(led, force=True, check=lambda u, b: ('gone', 'HTTP 404'))
            self.assertEqual(len(done), 1)
            self.assertEqual(recheck.run(led, force=True, check=lambda u, b: ('live', '')), [])
            self.assertEqual(led.summaries()[0]['state'], 'looks removed')


RAW = (b'From: Whitepages <support@whitepages.com>\r\nSubject: Verify\x07 request\r\nDate: Mon, 23 Nov 2026 12:00:00 +0000\r\n'
       b'Authentication-Results: mail.example; spf=pass; dkim=pass; dmarc=fail\r\nContent-Type: text/plain\r\n\r\nHello\x00 there\r\n')
HTML = b'From: a@b.c\r\nSubject: x\r\nContent-Type: text/html\r\n\r\n<script>alert(1)</script>'


class InboxTests(unittest.TestCase):
    def test_plain_text_sanitized_and_auth_parsed(self):
        m = inbox.summarize(RAW)
        self.assertEqual(m['subject'], 'Verify request'); self.assertNotIn('\x00', m['body'])
        self.assertEqual(m['auth'], 'spf=pass dkim=pass dmarc=fail'); self.assertTrue(m['date'])

    def test_html_is_never_returned(self):
        m = inbox.summarize(HTML); self.assertNotIn('script', m['body']); self.assertIn('HTML-only', m['body'])

    def test_body_truncated(self):
        big = b'From: a@b.c\r\nSubject: s\r\nContent-Type: text/plain\r\n\r\n' + b'x' * 20000
        self.assertEqual(len(inbox.summarize(big)['body']), inbox.BODY_MAX)

    def test_fetch_is_read_only_and_errors_hide_details(self):
        imap = MagicMock(); imap.__enter__.return_value = imap
        imap.search.return_value = ('OK', [b'1 2']); imap.fetch.return_value = ('OK', [(b'1', RAW)])
        with patch('inbox.LocalIMAP', return_value=imap):
            out = inbox.fetch_recent('pw')
        imap.select.assert_called_with('INBOX', readonly=True); self.assertEqual(len(out), 2)
        with patch('inbox.LocalIMAP', side_effect=OSError('secret detail')):
            with self.assertRaises(pipbot.PipError) as c: inbox.fetch_recent('pw')
        self.assertNotIn('secret', str(c.exception))


if __name__ == '__main__': unittest.main()
