import http.client, json, threading, unittest, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import server, pipbot, local_ai

class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http=server.Server(('127.0.0.1',0),server.Handler,'fake-tavily-key')
        cls.port=cls.http.server_address[1]
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True);cls.thread.start()
    @classmethod
    def tearDownClass(cls): cls.http.shutdown();cls.http.server_close()
    def req(self,method,path,data=None,host='127.0.0.1:8765',origin='http://127.0.0.1:8765',ctype='application/json'):
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        headers={'Host':host,'Origin':origin,'Content-Type':ctype};body=json.dumps(data).encode() if data is not None else None
        c.request(method,path,body,headers);r=c.getresponse();content=r.read();status=r.status;c.close();return status,content
    def test_page_and_private_files(self):
        self.assertEqual(self.req('GET','/')[0],200);self.assertEqual(self.req('GET','/pipbot.py')[0],404)
        self.assertEqual(self.req('GET','/privacy.html')[0],200)
        self.assertEqual(self.req('GET','/../../etc/passwd')[0],404)
    def test_reject_bad_origin_and_host(self):
        self.assertEqual(self.req('POST','/api/search',{},origin='https://evil.example')[0],403)
        self.assertEqual(self.req('GET','/',host='evil.example:8765')[0],403)
        self.assertEqual(self.req('POST','/api/search',{},ctype='text/plain')[0],415)
    def test_requires_consent(self):
        self.assertEqual(self.req('POST','/api/search',{'name':'Jane Doe','broker':'spokeo','provider':'searxng'})[0],400)
    def test_candidate_review_and_no_key_leak(self):
        candidate={'title':'Other Person','url':'https://spokeo.com/person','snippet':'Possible result','broker':'Spokeo','optout':'https://www.spokeo.com/optout'}
        fake=pipbot.SearchResults([candidate],1,3,[('brave','rate limited')])
        base={'name':'Jane Doe','place':'','broker':'spokeo','provider':'tavily','consent':True}
        with patch.object(pipbot,'search_tavily',return_value=fake) as search:
            status,b=self.req('POST','/api/search',base);d=json.loads(b);self.assertEqual(status,200);self.assertEqual(d['results'],[])
            status,b=self.req('POST','/api/search',{**base,'review':True});d=json.loads(b)
            self.assertEqual(len(d['results']),1);self.assertEqual(d['notes'],['brave: rate limited']);self.assertNotIn('fake-tavily-key',b.decode())
            self.assertEqual(d['results'][0]['broker_domain'], 'spokeo.com')
            self.assertEqual(search.call_args.args[2],'fake-tavily-key')
    def test_public_web_search_requires_consent_for_optional_identity_details(self):
        base={'name':'Jane Doe','place':'Chicago IL','broker':'web','provider':'tavily',
              'consent':True,'review':True,'address':'123 Main St','birthday':'1990-01-02','phone':'555-0100'}
        with patch.object(pipbot,'search_tavily',return_value=pipbot.SearchResults([],None,0)) as search:
            self.assertEqual(self.req('POST','/api/search',base)[0],400)
            self.assertEqual(self.req('POST','/api/search',{**base,'sensitive_consent':True,'birthday':'invalid'})[0],400)
            self.assertEqual(self.req('POST','/api/search',{**base,'sensitive_consent':True,'consent':False})[0],400)
            search.assert_not_called()
            status,raw=self.req('POST','/api/search',{**base,'sensitive_consent':True})
            self.assertEqual(status,200)
            self.assertIsNone(json.loads(raw)['optout'])
            self.assertEqual(search.call_args.args,('Jane Doe Chicago IL 123 Main St 1990-01-02 555-0100',None,'fake-tavily-key'))
            self.assertEqual(self.req('POST','/api/search',{**base,'provider':'searxng','sensitive_consent':True})[0],400)
    def test_public_web_results_identify_only_listed_broker_domains(self):
        results=pipbot.SearchResults([
            {'title':'Social profile','url':'https://linkedin.com/person','snippet':''},
            {'title':'Possible broker listing','url':'https://www.information.com/person','snippet':''},
            {'title':'Lookalike','url':'https://spokeo.com.evil.test/person','snippet':''},
        ],None,3)
        with patch.object(pipbot,'search_tavily',return_value=results):
            status,raw=self.req('POST','/api/search',{'name':'Jane Doe','broker':'web','provider':'tavily','consent':True,'review':True})
            self.assertEqual(status,200)
            self.assertEqual([item['broker_domain'] for item in json.loads(raw)['results']],
                             [None,'information.com',None])
    def test_email_offline_and_ai_opt_in(self):
        with patch.object(local_ai,'review',return_value='AI demo') as ai:
            status,b=self.req('POST','/api/email',{'message':'Subject: Hello\n\nHello','ai':False});self.assertEqual(status,200);self.assertIsNone(json.loads(b)['ai']);ai.assert_not_called()
            status,b=self.req('POST','/api/email',{'message':'Subject: Hello\n\nHello','ai':True});self.assertEqual(json.loads(b)['ai'],'AI demo');ai.assert_called_once()
    def test_assistant_context_is_opt_in_and_minimized(self):
        entry={'state':'waiting','name':'Private Name','listing':'https://example.test/secret'}
        search={'name':'Jane Doe','place':'','broker':'spokeo','results':[{'title':'Candidate','snippet':'Details','url':'https://example.test/secret'}]}
        with patch.object(self.http.ledger,'summaries',return_value=[entry]) as summaries, patch.object(local_ai,'ask',return_value='Advice') as ai:
            status,b=self.req('POST','/api/ask',{'question':'Help'})
            self.assertEqual(status,200);self.assertEqual(json.loads(b)['answer'],'Advice')
            self.assertEqual(ai.call_args.args,('Help',None,None));summaries.assert_not_called()
            status,b=self.req('POST','/api/ask',{'question':'Help','dashboard':True,'search':search})
            self.assertEqual(status,200)
            self.assertEqual(ai.call_args.args[1],{'total':1,'states':{'waiting':1}})
            self.assertNotIn('url',ai.call_args.args[2]['results'][0])
    def test_assistant_rejects_bad_context_and_surfaces_ai_errors(self):
        self.assertEqual(self.req('POST','/api/ask',{'question':'Help','search':{'results':'bad'}})[0],400)
        with patch.object(local_ai,'ask',side_effect=ValueError('Local AI unavailable.')):
            status,b=self.req('POST','/api/ask',{'question':'Help'})
            self.assertEqual(status,400);self.assertIn('Local AI unavailable',json.loads(b)['error'])
    def test_oversized(self): self.assertEqual(self.req('POST','/api/email',{'message':'x'*40000})[0],413)
if __name__=='__main__':unittest.main()
