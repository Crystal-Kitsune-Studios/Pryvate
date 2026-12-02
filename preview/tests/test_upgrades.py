import json, os, sys, unittest
from io import BytesIO
from email.message import EmailMessage
from unittest.mock import patch
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
import pipbot as p
import phishing

class Resp(BytesIO):
    def __enter__(self): return self
    def __exit__(self,*args): self.close()
class FakeOpener:
    def __init__(self,payload): self.payload=payload
    def open(self, request, timeout): return Resp(json.dumps(self.payload).encode())
class TestUpgrades(unittest.TestCase):
    def test_unavailable_engine_count(self):
        op=FakeOpener({'results':[], 'unresponsive_engines':[['brave','CAPTCHA'],['other','failed']]})
        r=p.search('example',p.BROKERS['spokeo'],opener=op)
        self.assertEqual(r.unavailable,2); self.assertEqual(r,[])
    def test_absent_diagnostics_unknown(self):
        op=FakeOpener({'results':[]})
        self.assertIsNone(p.search('example',p.BROKERS['spokeo'],opener=op).unavailable)
    def test_scan_propagates_diagnostics_and_partial_failure(self):
        def fake(q,b):
            if b.id=='spokeo': return p.SearchResults([{'broker':b.name}],3)
            raise p.PipError('offline')
        results, failures=p.execute_scan('Jane Doe','',[p.BROKERS['spokeo'],p.BROKERS['whitepages']],fake,0)
        self.assertEqual(results.diagnostics['Spokeo'],(1,3,None,[])); self.assertEqual(len(failures),1)
    def test_50_candidates_not_only_first_10(self):
        broker=p.BROKERS['spokeo']; items=[{'url':f'https://spokeo.com/{n}','title':'Jane Doe'} for n in range(60)]
        self.assertEqual(len(p.parse_results({'results':items},broker)),50)
    def make_mail(self, subject='Order', sender='Order <orders@not-mcafee.example>', text='Call customer care at +1 858 306 6625 to cancel your $118.99 order immediately.'):
        m=EmailMessage();m['From']=sender;m['To']='me@example.test';m['Subject']=subject;m.set_content(text);return m
    def test_callback_brand_and_attachment(self):
        m=self.make_mail('McAfee order');m.add_attachment(b'not a real file',maintype='application',subtype='vnd.openxmlformats-officedocument.wordprocessingml.document',filename='order.docx')
        with patch('socket.socket',side_effect=AssertionError('network forbidden')):
            result=phishing.report(m.as_bytes())
        for word in ['domain list','callback scams','Urgency','attachment(s)','not inspect']:
            self.assertIn(word,result)
    def test_html_mismatch(self):
        m=self.make_mail(sender='someone@example.test',text='Hi')
        m.add_alternative('<a href="https://bad.example/x">https://good.example/x</a>',subtype='html')
        self.assertIn('different domain',phishing.report(m.as_bytes()))
    def test_no_safe_verdict_and_missing_sender(self):
        report=phishing.report(b'Subject: Hello\n\nHello friend')
        self.assertIn('does NOT mean the message is safe',report)
    def test_spoofed_subdomain_is_not_brand(self):
        m=self.make_mail('McAfee notice','X <x@mcafee.com.bad.example>','Hi')
        self.assertTrue(any('domain list' in x for x in phishing.analyze(m.as_bytes())))
    def test_brand_subdomain_accepted_no_false_mismatch(self):
        m=self.make_mail('McAfee','X <x@alerts.mcafee.com>','Hi')
        self.assertFalse(any('domain list' in x for x in phishing.analyze(m.as_bytes())))
    def test_size_cap(self):
        with self.assertRaises(ValueError): phishing.report(b'x'*(phishing.MAX_EMAIL+1))
    def test_local_name_and_address_filter(self):
        self.assertTrue(p.has_words('Jane Doe in Chicago','Jane Doe'))
        self.assertFalse(p.has_words('Jane Doreen','Jane Doe'))
        self.assertTrue(p.has_words('100 Main Street','100 Main'))
        self.assertTrue(p.name_in_title('Axel Thornton - Downers Grove, IL','Axel Rainer Thornton'))
        self.assertTrue(p.name_in_title('Axel R. Thornton in Downers Grove','Axel Rainer Thornton'))
        self.assertFalse(p.name_in_title('Thornton Axel Realty','Axel Rainer Thornton'))
        self.assertFalse(p.name_in_title('Axel Smith and Bob Thornton','Axel Rainer Thornton'))
        self.assertFalse(p.name_in_title('Jane Doreen','Jane Doe'))
if __name__=='__main__': unittest.main()
