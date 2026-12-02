import http.client, json, os, tempfile, threading, unittest
from datetime import datetime, timedelta, timezone
import checklist, ledger, pipbot, server

SPOKEO = {'broker': 'spokeo', 'name': 'Jane Example', 'place': 'Illinois',
          'listing': 'https://www.spokeo.com/Jane-Example/Illinois/Chicago/p123?utm=x#frag'}
CUSTOM = {'broker': 'custom', 'broker_name': 'ExampleBroker', 'name': 'Jane Example',
          'optout_url': 'https://example.com/privacy/optout', 'listing': ''}


class BuildEntryTests(unittest.TestCase):
    def test_spokeo_url_cleaned_and_fixed_optout(self):
        e = checklist.build_entry({**SPOKEO, 'optout_url': 'https://evil.example/'})
        self.assertEqual(e['listing'], 'https://www.spokeo.com/Jane-Example/Illinois/Chicago/p123')
        self.assertEqual(e['optout_url'], 'https://www.spokeo.com/optout')

    def test_rejects_bad_urls_and_brokers(self):
        for bad in ('http://www.spokeo.com/a/b', 'https://evil.example/a/b', 'https://www.spokeo.com/',
                    'javascript:alert(1)', 'https://user:pw@www.spokeo.com/a/b', 'https://www.spokeo.com/a b', '', None):
            with self.assertRaises(pipbot.PipError): checklist.build_entry({**SPOKEO, 'listing': bad})
        with self.assertRaises(pipbot.PipError): checklist.build_entry({**SPOKEO, 'broker': 'nope'})
        with self.assertRaises(pipbot.PipError): checklist.build_entry({**SPOKEO, 'broker': ['spokeo']})

    def test_custom_requires_https_optout(self):
        self.assertEqual(checklist.build_entry(CUSTOM)['broker_name'], 'ExampleBroker')
        for bad in ('http://example.com/x', 'javascript:alert(1)', 'data:text/html,hi', '', None):
            with self.assertRaises(pipbot.PipError): checklist.build_entry({**CUSTOM, 'optout_url': bad})
        with self.assertRaises(pipbot.PipError): checklist.build_entry({**CUSTOM, 'broker_name': ''})


class ManualLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.led = ledger.Ledger(os.path.join(self.tmp.name, 'pip'))
        self.e = self.led.add_manual(checklist.build_entry(SPOKEO))
    def tearDown(self): self.tmp.cleanup()
    def state(self): return self.led.summaries()[0]['state']

    def test_flow(self):
        self.assertEqual(self.state(), 'not started')
        self.led.act_manual(self.e['id'], 'submitted'); self.assertEqual(self.state(), 'submitted')
        self.led.act_manual(self.e['id'], 'removed'); self.assertEqual(self.state(), 'removed')
        self.led.act_manual(self.e['id'], 'still_removed')
        self.led.act_manual(self.e['id'], 'reappeared'); self.assertEqual(self.state(), 'reappeared')
        self.led.act_manual(self.e['id'], 'restart'); self.assertEqual(self.state(), 'not started')

    def test_invalid_transitions(self):
        for act in ('removed', 'reappeared', 'restart', 'still_removed', 'bogus'):
            with self.assertRaises(ledger.LedgerError): self.led.act_manual(self.e['id'], act)
        with self.assertRaises(ledger.LedgerError): self.led.act_manual('missing', 'submitted')

    def test_time_based_states(self):
        now = datetime.now(timezone.utc); iso = lambda d: (now - d).replace(microsecond=0).isoformat()
        e = {'status': 'submitted', 'updated_at': iso(timedelta(days=4))}
        self.assertEqual(ledger.manual_state(e, now), 'verify removal')
        e = {'status': 'removed', 'updated_at': iso(timedelta(days=30)), 'recheck_days': 90}
        self.assertEqual(ledger.manual_state(e, now), 'removed')
        e['updated_at'] = iso(timedelta(days=91)); self.assertEqual(ledger.manual_state(e, now), 'recheck due')

    def test_manual_entries_never_fetched_by_recheck(self):
        self.led.act_manual(self.e['id'], 'submitted')
        self.assertEqual(self.led.summaries()[0]['kind'], 'manual')
        import recheck
        self.assertEqual(recheck.run(self.led, force=True, check=lambda *a: self.fail('fetched a manual entry')), [])


class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(); os.environ['PIP_DATA_DIR'] = cls.tmp.name
        cls.http = server.Server(('127.0.0.1', 0), server.Handler, 'k')
        cls.port = cls.http.server_address[1]; threading.Thread(target=cls.http.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown(); cls.http.server_close(); os.environ.pop('PIP_DATA_DIR', None); cls.tmp.cleanup()
    def post(self, path, body):
        c = http.client.HTTPConnection('127.0.0.1', self.port); host = f'127.0.0.1:{server.PORT}'
        c.request('POST', path, json.dumps(body), {'Host': host, 'Content-Type': 'application/json', 'Origin': 'http://' + host})
        r = c.getresponse(); return r.status, json.loads(r.read())

    def test_add_update_and_validation(self):
        s, d = self.post('/api/checklist/add', SPOKEO); self.assertEqual(s, 200)
        self.assertEqual({b['id'] for b in d['brokers']}, {'spokeo', 'custom'})
        eid = d['requests'][0]['id']
        s, d = self.post('/api/checklist/update', {'id': eid, 'action': 'submitted'})
        self.assertEqual((s, d['requests'][0]['state']), (200, 'submitted'))
        self.assertEqual(self.post('/api/checklist/update', {'id': eid, 'action': 'restart'})[0], 400)
        self.assertEqual(self.post('/api/checklist/add', {**SPOKEO, 'listing': 'https://evil.example/a/b'})[0], 400)
        self.assertEqual(self.post('/api/checklist/update', {'id': 5, 'action': 'removed'})[0], 400)
if __name__ == '__main__': unittest.main()
