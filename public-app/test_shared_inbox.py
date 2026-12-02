import unittest

from shared_inbox import SharedInboxError, find_responses, new_request_message_id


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


if __name__ == '__main__':
    unittest.main()
