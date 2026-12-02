import ssl, unittest
from unittest.mock import patch, MagicMock
import optout, pipbot

VALID={'name':'Jane Example','place':'Illinois','listing':'https://www.whitepages.com/name/Jane-Example/Chicago-IL?tracking=abc','verified':True,'authorized':True}

class OptOutTests(unittest.TestCase):
    def test_draft_fixed_destinations_and_strip_tracking(self):
        d=optout.make_draft({**VALID,'to':'attacker@example.com'})
        self.assertEqual(d['to'], 'privacyrequest@whitepages.com')
        self.assertEqual(d['from'],'pip@pryvate.me')
        self.assertNotIn('tracking',d['body'])
        self.assertIn('Jane Example',d['body'])
    def test_requires_confirmations_and_valid_url(self):
        for update in ({'verified':False},{'authorized':False},{'listing':'https://whitepages.com.evil.test/name/Jane/Test'},{'listing':'https://www.whitepages.com@evil.test/name/Jane/Test'},{'listing':'http://whitepages.com/name/Jane/Test'},{'listing':'https://whitepages.com:444/name/Jane/Test'},{'listing':'https://whitepages.com/search'}):
            with self.subTest(update=update), self.assertRaises(pipbot.PipError): optout.make_draft({**VALID,**update})
    def test_non_email_broker_rejected_and_recipient_not_overridable(self):
        with self.assertRaises(pipbot.PipError): optout.make_draft({**VALID,'broker':'peoplefinders'})
        with self.assertRaises(pipbot.PipError): optout.make_draft({**VALID,'broker':'evil'})
    def test_spokeo_assistance_uses_fixed_recipient_and_person_url(self):
        data={**VALID, 'broker':'spokeo', 'listing':'https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678?track=1', 'to':'attacker@example.com'}
        draft=optout.make_draft(data)
        self.assertEqual(draft['to'],'privacy@spokeo.com')
        self.assertIn('advise whether you can process this request by email',draft['body'])
        self.assertNotIn('track=1',draft['body'])
        for listing in ('https://spokeo.com.evil.test/Jane/Chicago/IL/p1234',
                        'https://spokeo.com/optout',
                        'https://spokeo.com/Jane/Chicago/IL/not-a-profile'):
            with self.subTest(listing=listing), self.assertRaises(pipbot.PipError):
                optout.make_draft({**data,'listing':listing})
    @patch('optout.LocalSMTP')
    def test_message_has_date_and_message_id(self,ctor):
        smtp=ctor.return_value.__enter__.return_value;smtp.send_message.return_value={}
        optout.deliver(optout.make_draft(VALID),'password')
        m=smtp.send_message.call_args.args[0]
        self.assertTrue(m['Date']);self.assertTrue(m['Message-ID'].endswith('@pryvate.me>'))
    @patch('optout.deliver',return_value=None)
    def test_explicit_confirmation_and_single_use(self,deliver):
        r=optout.Requests('password');p=r.prepare(VALID)
        with self.assertRaises(pipbot.PipError): r.send({'token':p['token']})
        deliver.assert_not_called()
        r.send({'token':p['token'],'confirm':True});deliver.assert_called_once()
        with self.assertRaises(pipbot.PipError): r.send({'token':p['token'],'confirm':True})
    @patch('optout.deliver',return_value=None)
    def test_disabled_and_expired(self,deliver):
        r=optout.Requests();p=r.prepare(VALID)
        self.assertFalse(p['enabled'])
        with self.assertRaises(pipbot.PipError): r.send({'token':p['token'],'confirm':True})
        r=optout.Requests('password');p=r.prepare(VALID);r.pending['time']-=optout.PREVIEW_TTL+1
        with self.assertRaises(pipbot.PipError): r.send({'token':p['token'],'confirm':True})
        deliver.assert_not_called()
    @patch('optout.LocalSMTP')
    def test_verified_tls_and_fixed_smtp_envelope(self,ctor):
        smtp=ctor.return_value.__enter__.return_value;smtp.send_message.return_value={}
        self.assertIsNone(optout.deliver(optout.make_draft(VALID),'password'))
        ctor.assert_called_once_with(optout.SMTP_NAME,587,timeout=20)
        ctx=smtp.starttls.call_args.kwargs['context']
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED);self.assertTrue(ctx.check_hostname)
        smtp.login.assert_called_once_with('pip@pryvate.me','password')
        self.assertEqual(smtp.send_message.call_args.kwargs['to_addrs'],[optout.TO])
    @patch('optout.LocalSMTP')
    def test_uncertain_send_error_not_claimed_unsent(self,ctor):
        smtp=ctor.return_value.__enter__.return_value;smtp.send_message.side_effect=OSError('test')
        self.assertIn('uncertain',optout.deliver(optout.make_draft(VALID),'password'))

if __name__=='__main__': unittest.main()
