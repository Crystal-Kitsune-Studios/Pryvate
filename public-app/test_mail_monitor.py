import unittest

from mail_monitor import has_later_message
from mail_oauth import MailOAuth, OAuthError
from test_mail_oauth import Opener


class MailMonitorTests(unittest.TestCase):
    def test_google_checks_selected_thread_and_stops_on_any_later_message(self):
        anchor = {'id': 'sent', 'internalDate': '1000'}
        for messages, expected in [([anchor], False),
                                   ([{'id': 'older', 'internalDate': '999'}, anchor], False),
                                   ([anchor, {'id': 'reply', 'internalDate': '1000'}], True),
                                   ([anchor, {'id': 'followup', 'internalDate': '1001'}], True)]:
            oauth = MailOAuth('google', 'client', 'secret', 'https://app.example',
                              Opener({'id': 'thread', 'messages': messages}))
            self.assertEqual(has_later_message(oauth, 'access', 'thread', 'sent'), expected)

    def test_google_missing_anchor_or_truncated_thread_fails_closed(self):
        for thread in ({'id': 'thread', 'messages': [{'id': 'other', 'internalDate': '1000'}]},
                       {'id': 'thread', 'messages': [{'id': 'sent'}]},
                       {'id': 'other', 'messages': [{'id': 'sent', 'internalDate': '1000'}]},
                       {'id': 'thread', 'messages': [{'id': str(i), 'internalDate': '1000'} for i in range(101)]}):
            oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', Opener(thread))
            with self.assertRaises(OAuthError):
                has_later_message(oauth, 'access', 'thread', 'sent')

    def test_microsoft_stops_on_later_item_and_rejects_incomplete_pages(self):
        anchor = {'id': 'sent', 'conversationId': 'thread', 'receivedDateTime': '2026-01-01T12:00:00Z'}
        reply = {'id': 'reply', 'conversationId': 'thread', 'receivedDateTime': '2026-01-02T12:00:00Z'}
        for page, expected in [({'value': [anchor]}, False), ({'value': [anchor, reply]}, True)]:
            oauth = MailOAuth('microsoft', 'client', 'secret', 'https://app.example', Opener(page))
            self.assertEqual(has_later_message(oauth, 'access', 'thread', 'sent'), expected)
        for page in ({'value': [anchor], '@odata.nextLink': 'https://example.test/next'},
                     {'value': [reply]}, {'value': [anchor, dict(reply, conversationId='other')]}):
            oauth = MailOAuth('microsoft', 'client', 'secret', 'https://app.example', Opener(page))
            with self.assertRaises(OAuthError):
                has_later_message(oauth, 'access', 'thread', 'sent')


if __name__ == '__main__':
    unittest.main()
