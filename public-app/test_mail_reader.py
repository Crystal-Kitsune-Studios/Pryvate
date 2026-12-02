import unittest
from urllib.parse import parse_qs, urlsplit

from mail_oauth import MailOAuth, OAuthError
from mail_reader import recent_sent
from test_mail_oauth import Opener


class MailReaderTests(unittest.TestCase):
    def test_google_recent_sent_uses_metadata_only_and_sanitizes_output(self):
        page = {'messages': [{'id': 'msg1', 'threadId': 'thread1'}]}
        message = {'id': 'msg1', 'threadId': 'thread1', 'labelIds': ['SENT'], 'internalDate': '1767268800000',
                   'payload': {'headers': [{'name': 'Subject', 'value': 'Request\nupdate'},
                                           {'name': 'To', 'value': 'Broker <broker@example.test>'}]}}
        opener = Opener(page, message)
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', opener)
        result = recent_sent(oauth, 'access-token')
        self.assertEqual(result[0]['subject'], 'Request update')
        self.assertEqual(result[0]['recipients'], ['broker@example.test'])
        self.assertEqual(result[0]['conversation_id'], 'thread1')
        self.assertEqual(parse_qs(urlsplit(opener.requests[1].full_url).query)['format'], ['metadata'])
        self.assertNotIn('access-token', opener.requests[0].full_url)

    def test_microsoft_returns_only_sent_metadata(self):
        page = {'value': [{'id': 'msg', 'conversationId': 'thread', 'subject': 'Request',
                           'sentDateTime': '2026-01-01T12:00:00Z',
                           'toRecipients': [{'emailAddress': {'address': 'broker@example.test'}}]}]}
        opener = Opener(page)
        oauth = MailOAuth('microsoft', 'client', 'secret', 'https://app.example', opener)
        result = recent_sent(oauth, 'access-token')
        self.assertEqual(result[0]['recipients'], ['broker@example.test'])
        self.assertEqual(result[0]['sent_at'], '2026-01-01T12:00:00+00:00')
        self.assertIn('/mailFolders/sentitems/messages', opener.requests[0].full_url)

    def test_invalid_or_non_sent_results_fail_closed(self):
        for result in ({'id': 'msg', 'threadId': 'thread', 'labelIds': [], 'payload': {}},
                       {'id': 'msg', 'threadId': 'thread', 'labelIds': None, 'payload': {}},
                       {'id': 'msg', 'threadId': 'thread', 'labelIds': ['SENT'], 'payload': None}):
            with self.subTest(result=result):
                oauth = MailOAuth('google', 'client', 'secret', 'https://app.example',
                                  Opener({'messages': [{'id': 'msg'}]}, result))
                with self.assertRaises(OAuthError):
                    recent_sent(oauth, 'access-token')


if __name__ == '__main__':
    unittest.main()
