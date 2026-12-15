import json, os, sys, unittest
from io import BytesIO
from urllib.error import HTTPError
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
import pipbot as p
class Resp(BytesIO):
    def __enter__(self): return self
    def __exit__(self,*args): self.close()
class Opener:
    def __init__(self,payload=None,error=None): self.payload=payload; self.error=error; self.request=None
    def open(self,req,timeout):
        self.request=req
        if self.error: raise self.error
        return Resp(json.dumps(self.payload).encode())
class TestProviders(unittest.TestCase):
    def setUp(self): self.b=p.BROKERS['spokeo']
    def test_broker_domain_classification_requires_a_real_listed_host(self):
        self.assertEqual(p.broker_search_domain('https://www.information.com/person'), 'information.com')
        self.assertIsNone(p.broker_search_domain('https://linkedin.com/person'))
        self.assertIsNone(p.broker_search_domain('https://spokeo.com.evil.test/person'))
        self.assertIsNone(p.broker_search_domain('https://spokeo.com@evil.test/person'))
        self.assertIsNone(p.broker_search_domain('http://spokeo.com/person'))
        self.assertIsNone(p.broker_search_domain('https://spokeo.com:8443/person'))
    def test_findaneighborhood_is_in_a_broker_group_and_safe_to_classify(self):
        domain = 'findaneighborhood.com'
        groups = [p.broker_search_group(i) for i in range(p.BROKER_SEARCH_GROUPS)]
        self.assertEqual(sum(domain in group for group in groups), 1)
        group = next(group for group in groups if domain in group)
        op=Opener({'results':[
            {'url':'https://www.findaneighborhood.com/people/jane-doe/il/example', 'title':'Jane Doe'},
            {'url':'https://findaneighborhood.com.evil.test/person', 'title':'Lookalike'},
        ]})
        results=p.search_tavily('Jane Doe Example IL', None, 'fake-token', op, domains=group)
        self.assertIn(domain, json.loads(op.request.data)['include_domains'])
        self.assertEqual(len(results), 1)
        self.assertEqual(p.broker_search_domain(results[0]['url']), domain)
        self.assertIsNone(p.broker_search_domain('https://findaneighborhood.com.evil.test/person'))
    def test_new_broker_domains_are_grouped_and_classified_safely(self):
        domains = (
            'peoplebyname.com', 'peoplewhiz.com', 'peoplefind.com', 'peoplesearchnow.com',
            'advancedbackgroundchecks.com', 'cyberbackgroundchecks.com', 'fastbackgroundcheck.com',
            'idcrawl.com', 'gladiknow.com', 'publicrecords.us', 'persopo.com',
            'peoplefinder.com', 'peoplewhizr.com', 'peoplesearch.com', 'dobsearch.com', 'privateeye.com',
        )
        groups = [p.broker_search_group(i) for i in range(p.BROKER_SEARCH_GROUPS)]
        for domain in domains:
            with self.subTest(domain=domain):
                self.assertEqual(sum(domain in group for group in groups), 1)
                group = next(group for group in groups if domain in group)
                op = Opener({'results': [
                    {'url': 'https://www.' + domain + '/person', 'title': 'Candidate'},
                    {'url': 'https://' + domain + '.evil.test/person', 'title': 'Lookalike'},
                ]})
                results = p.search_tavily('Example Person', None, 'fake-token', op, domains=group)
                self.assertIn(domain, json.loads(op.request.data)['include_domains'])
                self.assertEqual(len(results), 1)
                self.assertEqual(p.broker_search_domain(results[0]['url']), domain)
                self.assertIsNone(p.broker_search_domain('https://' + domain + '.evil.test/person'))

    def test_second_batch_domains_are_grouped_and_reject_lookalikes(self):
        domains = (
            'checkpeople.com', 'mylife.com', 'infotracer.com', 'smartbackgroundchecks.com', 'socialcatfish.com',
            'usa-people-search.com', 'usphonebook.com', 'veripages.com', 'wyty.com', '411.com',
            'publicrecordsnow.com', 'recordsfinder.com', 'searchquarry.com', 'staterecords.org',
            'voterrecords.com', 'spydialer.com', 'numlookup.com', 'sync.me', 'searchusapeople.com',
            'addresssearch.com', 'americaphonebook.com', 'callersmart.com', 'affordablebackgroundchecks.com',
        )
        groups = [p.broker_search_group(i) for i in range(p.BROKER_SEARCH_GROUPS)]
        self.assertEqual(len(p.BROKER_SEARCH_DOMAINS), len(set(p.BROKER_SEARCH_DOMAINS)))
        for domain in domains:
            with self.subTest(domain=domain):
                self.assertEqual(sum(domain in group for group in groups), 1)
                group = next(group for group in groups if domain in group)
                op = Opener({'results': [
                    {'url': 'https://www.' + domain + '/person', 'title': 'Candidate'},
                    {'url': 'https://' + domain + '.evil.test/person', 'title': 'Lookalike'},
                ]})
                results = p.search_tavily('Example Person', None, 'fake-token', op, domains=group)
                self.assertIn(domain, json.loads(op.request.data)['include_domains'])
                self.assertEqual(len(results), 1)
                self.assertEqual(p.broker_search_domain(results[0]['url']), domain)
                self.assertIsNone(p.broker_search_domain('https://' + domain + '.evil.test/person'))

    def test_tavily_api_and_allowlist(self):
        op=Opener({'results':[{'url':'https://www.spokeo.com/x','title':'Jane Doe'}, {'url':'https://example.test/x','title':'Unrelated'}]})
        result=p.search_tavily('site:spokeo.com "Jane Doe"',self.b,'fake-token',op)
        self.assertEqual(op.request.method,'POST');self.assertEqual(op.request.full_url,'https://api.tavily.com/search')
        self.assertEqual(op.request.get_header('Authorization'),'Bearer fake-token')
        req=json.loads(op.request.data);self.assertEqual(req['include_domains'],['spokeo.com']);self.assertEqual(req['search_depth'],'basic');self.assertFalse(req['include_raw_content'])
        self.assertEqual(result.raw_count,2);self.assertEqual(len(result),1);self.assertIsNone(result.unavailable)
    def test_public_web_search_returns_unverified_safe_links_without_domain_filter(self):
        op=Opener({'results':[
            {'url':'https://example.test/person?tracking=private#details','title':'<b>Candidate</b>','content':'Snippet'},
            {'url':'https://example.test/person?other=1','title':'Duplicate'},
            {'url':'http://example.test/person'}, {'url':'https://127.0.0.1/private'},
            {'url':'https://attacker@site.test/person'}, {'url':'https://service.local/person'},
        ]})
        results=p.search_tavily('Example Person',None,'fake-token',op)
        self.assertNotIn('include_domains',json.loads(op.request.data))
        self.assertEqual(len(results),1)
        self.assertEqual(results[0],{'url':'https://example.test/person','title':'Candidate','snippet':'Snippet'})
    def test_broker_domain_search_filters_untrusted_results(self):
        op=Opener({'results':[
            {'url':'https://unmask.com/person','title':'Candidate'},
            {'url':'https://www.information.com/person','title':'Candidate'},
            {'url':'https://unmask.com.evil.test/person','title':'Unrelated'},
        ]})
        results=p.search_tavily('Example Person',None,'fake-token',op,domains=p.BROKER_SEARCH_DOMAINS)
        self.assertIn('unmask.com',json.loads(op.request.data)['include_domains'])
        self.assertIn('information.com',json.loads(op.request.data)['include_domains'])
        self.assertEqual([x['url'] for x in results],
                         ['https://unmask.com/person','https://www.information.com/person'])
        with self.assertRaises(p.PipError):
            p.search_tavily('Example Person',None,'fake-token',op,domains=('evil.test',))
    def test_expanded_broker_search_classifies_reported_sites_without_trusting_lookalikes(self):
        domains = (
            'peoplesearcher.com', 'privaterecords.net', 'checksecrets.com', 'peoplesearch123.com',
            'yellowbook.com', 'backgroundcheckers.net', 'peoplesmart.com', 'zabasearch.com',
            'mugshotlook.com', 'people.yellowpages.com', 'inmatessearcher.com', 'numberguru.com',
            'addresses.com', 'peoplesearchusa.org', 'neighborwho.com', 'anywho.com',
            'sealedrecords.net', 'reversephonelookup.com', 'privatereports.com', 'ownerly.com',
            'secretinfo.org', 'bumper.com', 'publicsearcher.com', 'personsearchers.com',
            'weinform.org', 'truthrecord.org', 'freepeoplesearch.com', 'spyfly.com',
            'kidslivesafe.com', 'searchpublicrecords.com', 'publicdatacheck.com',
            'publicinfoservices.com', 'peoplewin.com', 'publicrecordreports.com', 'lookify.io',
            'truthed.com',
        )
        op=Opener({'results':[
            {'url':'https://people.yellowpages.com/person','title':'Candidate'},
            {'url':'https://www.numberguru.com/person','title':'Candidate'},
            {'url':'https://people.yellowpages.com.evil.test/person','title':'Lookalike'},
        ]})
        results=p.search_tavily('Example Person',None,'fake-token',op,domains=p.BROKER_SEARCH_DOMAINS)
        self.assertTrue(set(domains).issubset(json.loads(op.request.data)['include_domains']))
        self.assertEqual([p.broker_search_domain(item['url']) for item in results],
                         ['people.yellowpages.com','numberguru.com'])
        self.assertIsNone(p.broker_search_domain('https://www.yellowpages.com/person'))
        self.assertIsNone(p.broker_search_domain('https://numberguru.com.evil.test/person'))
    def test_http_error_never_shows_key(self):
        err=HTTPError('https://api.tavily.com/search',429,'fake-token',{},None)
        with self.assertRaises(p.PipError) as cm:p.search_tavily('q',self.b,'fake-token',Opener(error=err))
        self.assertIn('rate',str(cm.exception));self.assertNotIn('fake-token',str(cm.exception))
    def test_no_newline_key(self):
        with self.assertRaises(p.PipError):p.search_tavily('q',self.b,'bad\nsecret',Opener({}))
    def test_searx_classifies_engine_errors(self):
        op=Opener({'results':[{'url':'https://example.test'}],'unresponsive_engines':[['brave','too many requests'],['duckduckgo','CAPTCHA'],['misc','message with user name']]})
        r=p.search('q',self.b,op)
        self.assertEqual((len(r),r.raw_count,r.unavailable),(0,1,3))
        self.assertEqual(r.engine_notes,[('brave','rate limited'),('duckduckgo','CAPTCHA'),('misc','unavailable')])
    def test_missing_results_is_error(self):
        with self.assertRaises(p.PipError):p.search_tavily('q',self.b,'fake-token',Opener({'results':'bad'}))
if __name__=='__main__':unittest.main()

class TestCandidateReview(unittest.TestCase):
    def test_terminal_control_characters_removed(self):
        self.assertNotIn('\x1b',p.terminal_text('title\x1b[31m'))
    def test_review_candidates_flag_is_present(self):
        from subprocess import run
        result=run([sys.executable,os.path.join(os.path.dirname(os.path.dirname(__file__)),'pipbot.py'),'scan','--help'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0)
        self.assertIn('--review-candidates',result.stdout)
    def test_candidates_are_only_displayed_with_explicit_flag(self):
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        candidate={'broker':'Spokeo','title':'Unrelated listing','url':'https://spokeo.com/record','snippet':'candidate only','optout':'https://www.spokeo.com/optout'}
        def fake(q,b):return p.SearchResults([candidate],0,1)
        def run_case(flag):
            argv=['pipbot.py','scan','--broker','spokeo']+flag
            out=StringIO()
            with patch.object(sys,'argv',argv), patch('builtins.input',side_effect=['y','Jane Doe','','']), patch.object(p,'search',fake), redirect_stdout(out):
                p.main()
            return out.getvalue()
        self.assertNotIn('Unrelated listing',run_case([]))
        selected=run_case(['--review-candidates'])
        self.assertIn('Unverified candidates for private review',selected)
        self.assertIn('Unrelated listing',selected)
