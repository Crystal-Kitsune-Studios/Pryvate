import unittest

from shared_inbox import SharedInboxError, find_responses, new_request_message_id, present_reply


class FakeIMAP:
    def __init__(self, headers, searches=None):
        self.headers = headers
        self.searches = searches or [b'1 2', b'2']
        self.calls = []
        self.selected_readonly = False

    def __call__(self, host, port, *, ssl_context, timeout):
        self.host, self.port, self.context = host, port, ssl_context
        return self

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def login(self, user, password): self.user = user
    def select(self, folder, readonly=False):
        self.selected_readonly = readonly
        return 'OK', [b'2']

    def uid(self, command, *args):
        self.calls.append((command, args))
        if command == 'search':
            return 'OK', [self.searches.pop(0)]
        uid = args[0]
        return 'OK', [(f'1 (UID {uid} BODY[HEADER]'.encode(), self.headers[uid]), b')']


class SharedInboxTests(unittest.TestCase):
    def test_exact_thread_reference_only_and_read_only(self):
        request = new_request_message_id()
        other = new_request_message_id()
        client = FakeIMAP({
            '1': f'In-Reply-To: {request}\r\nSubject: Acknowledgment\r\n\r\n'.encode(),
            '2': f'References: {other}\r\nSubject: Unrelated\r\n\r\n'.encode(),
        })
        matches = find_responses('password', request, client_factory=client)
        self.assertEqual(len(matches), 1)
        self.assertIn(b'Acknowledgment', matches[0])
        self.assertTrue(client.selected_readonly)
        self.assertTrue(client.context.check_hostname)
        self.assertEqual(client.user, 'pip@pryvate.me')
        self.assertTrue(all(call[0] in ('search', 'fetch') for call in client.calls))

    def test_invalid_or_incomplete_data_fails_closed(self):
        request = new_request_message_id()
        for headers, searches in [
            ({'1': b'Incomplete: value\r\n'}, [b'1', b'']),
            ({'1': b'X: ' + b'x' * 16385 + b'\r\n\r\n'}, [b'1', b'']),
            ({}, [b' '.join(str(i).encode() for i in range(1, 102)), b'']),
            ({}, [b'not-a-uid', b'']),
        ]:
            with self.subTest(searches=searches), self.assertRaises(SharedInboxError):
                find_responses('password', request, client_factory=FakeIMAP(headers, searches))
        with self.assertRaises(ValueError):
            find_responses('password', '<arbitrary@example.com>', client_factory=FakeIMAP({}))

    def test_provider_errors_do_not_expose_details(self):
        def fail(*args, **kwargs):
            raise OSError('sensitive detail')
        with self.assertRaisesRegex(SharedInboxError, '^Shared inbox is unavailable\\.$'):
            find_responses('password', new_request_message_id(), client_factory=fail)

    def test_cross_request_references_are_not_attributed(self):
        first, second = new_request_message_id(), new_request_message_id()
        client = FakeIMAP({'1': f'References: {first} {second}\r\n\r\n'.encode()}, [b'1', b''])
        with self.assertRaisesRegex(SharedInboxError, 'multiple requests'):
            find_responses('password', first, client_factory=client)

    def test_uid_mismatch_does_not_return_someone_elses_message(self):
        request = new_request_message_id()
        class WrongUID(FakeIMAP):
            def uid(self, command, *args):
                if command == 'fetch':
                    return 'OK', [(b'1 (UID 2 BODY[HEADER]', f'In-Reply-To: {request}\r\n\r\n'.encode())]
                return super().uid(command, *args)
        with self.assertRaises(SharedInboxError):
            find_responses('password', request, client_factory=WrongUID({}, [b'1', b'']))

    def test_followup_reply_can_reference_either_message(self):
        request, followup = new_request_message_id(), new_request_message_id()
        client = FakeIMAP({'1': f'In-Reply-To: {followup}\r\nReferences: {request} {followup}\r\n\r\n'.encode()},
                          [b'1', b'', b'1', b''])
        self.assertEqual(len(find_responses('password', request, related_ids=(followup,), client_factory=client)), 1)

    def test_owner_view_fetches_bounded_reply_and_strips_html_active_content(self):
        request = new_request_message_id()
        raw = (f'From: Whitepages Privacy <privacy@example.test>\r\n'
               f'Subject: Re: Privacy request\r\nIn-Reply-To: {request}\r\n'
               'Content-Type: text/html; charset=utf-8\r\n\r\n'
               '<p>We received your request.</p><script>runThis()</script>'
               '<a href="https://example.test/verify">Review details</a>').encode()
        client = FakeIMAP({'1': raw}, [b'1', b''])
        matches = find_responses('password', request, include_body=True, client_factory=client)
        self.assertEqual(len(matches), 1)
        self.assertIn('BODY.PEEK[]<0.65537>', client.calls[-1][1][1])
        reply = present_reply(matches[0])
        self.assertEqual(reply['from'], 'Whitepages Privacy <privacy@example.test>')
        self.assertIn('We received your request.', reply['body'])
        self.assertIn('Review details', reply['body'])
        self.assertNotIn('runThis', reply['body'])
        self.assertNotIn('https://example.test/verify', reply['body'])
        self.assertFalse(reply['attachments_omitted'])

    def test_owner_view_omits_attached_email_contents(self):
        raw = (b'From: Whitepages <privacy@example.test>\r\n'
               b'Subject: Re: Privacy request\r\n'
               b'MIME-Version: 1.0\r\n'
               b'Content-Type: multipart/mixed; boundary="reply-boundary"\r\n\r\n'
               b'--reply-boundary\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'
               b'We received your request.\r\n'
               b'--reply-boundary\r\nContent-Type: message/rfc822\r\n'
               b'Content-Disposition: attachment; filename="forwarded.eml"\r\n\r\n'
               b'From: Another person <another@example.test>\r\n'
               b'Content-Type: text/plain; charset=utf-8\r\n\r\n'
               b'Private forwarded content.\r\n'
               b'--reply-boundary--\r\n')
        reply = present_reply(raw)
        self.assertEqual(reply['body'], 'We received your request.')
        self.assertTrue(reply['attachments_omitted'])

    def test_owner_view_redacts_plain_text_urls(self):
        raw = (b'From: Spokeo <support@example.test>\r\n'
               b'Subject: Re: Privacy request\r\n'
               b'Content-Type: text/plain; charset=utf-8\r\n\r\n'
               b'Use this link: https://help.example.test/ticket?auth_token=secret to continue.')

        reply = present_reply(raw)

        self.assertIn('Use this link: [link omitted] to continue.', reply['body'])
        self.assertNotIn('auth_token', reply['body'])
        self.assertNotIn('secret', reply['body'])

    def test_malformed_multipart_reply_shows_headers_but_omits_body(self):
        request = new_request_message_id()
        raw = (f'From: Whitepages <privacy@example.test>\r\n'
               f'Subject: Re: Privacy request\r\nIn-Reply-To: {request}\r\n'
               'Content-Type: multipart/mixed; boundary="expected-boundary"\r\n\r\n'
               'This malformed body may contain attachments and must not be shown.').encode()
        client = FakeIMAP({'1': raw}, [b'1', b''])

        matches = find_responses('password', request, include_body=True, client_factory=client)
        self.assertEqual(len(matches), 1)
        reply = present_reply(matches[0])
        self.assertEqual(reply['from'], 'Whitepages <privacy@example.test>')
        self.assertEqual(reply['body'], 'The reply body could not be displayed safely. Attachments are not shown.')
        self.assertTrue(reply['attachments_omitted'])
        self.assertNotIn('malformed body', reply['body'])


if __name__ == '__main__':
    unittest.main()
