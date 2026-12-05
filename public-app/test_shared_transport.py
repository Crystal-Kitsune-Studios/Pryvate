import smtplib
import unittest

from shared_inbox import new_request_message_id
from shared_transport import send_message


class SMTP:
    def __init__(self):
        self.sent = []
        self.refused = {}
    def __call__(self, host, port, timeout, context):
        self.host, self.port, self.timeout = host, port, timeout
        self.context = context
        return self
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def login(self, user, password): self.user = user
    def send_message(self, message, **kwargs):
        self.sent.append((message, kwargs))
        return self.refused


class SharedTransportTests(unittest.TestCase):
    def setUp(self):
        self.smtp = SMTP()
        self.draft = {'from': 'pip@pryvate.me', 'to': 'privacyrequest@whitepages.com',
                      'subject': 'Privacy request', 'body': 'Request text.'}

    def test_verified_tls_fixed_envelope_and_reply_thread(self):
        message_id, original = new_request_message_id(), new_request_message_id()
        send_message('password', self.draft, message_id, original, smtp_factory=self.smtp)
        message, envelope = self.smtp.sent[0]
        self.assertTrue(self.smtp.context.check_hostname)
        self.assertEqual(self.smtp.port, 465)
        self.assertEqual(self.smtp.user, 'pip@pryvate.me')
        self.assertEqual(envelope, {'from_addr': 'pip@pryvate.me', 'to_addrs': ['privacyrequest@whitepages.com']})
        self.assertEqual(message['In-Reply-To'], original)
        self.assertEqual(message['References'], original)
        self.assertEqual(message['Message-ID'], message_id)

    def test_unsafe_recipients_and_refusals_do_not_succeed(self):
        with self.assertRaises(ValueError):
            send_message('password', self.draft | {'to': 'attacker@example.test'}, new_request_message_id(),
                         smtp_factory=self.smtp)
        self.smtp.refused = {'privacyrequest@whitepages.com': (550, b'no')}
        with self.assertRaises(smtplib.SMTPException):
            send_message('password', self.draft, new_request_message_id(), smtp_factory=self.smtp)

    def test_whitepages_support_is_an_allowed_envelope(self):
        send_message('password', self.draft | {'to': 'support@whitepages.com'}, new_request_message_id(),
                     smtp_factory=self.smtp)
        self.assertEqual(self.smtp.sent[0][1]['to_addrs'], ['support@whitepages.com'])


if __name__ == '__main__':
    unittest.main()
