import base64
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pulsar'))
import private_browser_worker
import browser_queue_worker

IMAGE = 'sha256:' + 'a' * 64
DETAILS = {'listing': 'https://www.spokeo.com/Example/City/CA/p12345678', 'email': 'person@example.test'}


class UnixTransportTests(unittest.TestCase):
    def test_api_post_uses_private_socket_and_rejects_open_permissions(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.headers['Authorization'],
                                 json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                body = b'{"job":null}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'api.sock')
            with socketserver.UnixStreamServer(path, Handler) as server:
                os.chmod(path, 0o600)
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    self.assertEqual(browser_queue_worker.api_post('', 'test-token', '/api/private-worker/claim',
                                                                    {}, socket_path=path), {'job': None})
                    self.assertEqual(requests, [('/api/private-worker/claim', 'Bearer test-token', {})])
                    os.chmod(path, 0o666)
                    with self.assertRaises(ValueError):
                        browser_queue_worker.api_post('', 'test-token', '/api/private-worker/claim',
                                                      {}, socket_path=path)
                    os.chmod(path, 0o600)
                    os.chmod(directory, 0o755)
                    with self.assertRaises(ValueError):
                        browser_queue_worker.api_post('', 'test-token', '/api/private-worker/claim',
                                                      {}, socket_path=path)
                finally:
                    server.shutdown()
                    thread.join()
        with self.assertRaises(ValueError):
            browser_queue_worker.api_connection('', 5, socket_path='relative.sock')


class ContainerWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.temp.name) / 'fake-runtime'
        self.log = Path(self.temp.name) / 'args.jsonl'
        self.baseline = Path(self.temp.name) / 'baseline.json'
        self.profile = Path(self.temp.name) / 'chromium.json'
        self.baseline.write_text(json.dumps({
            'defaultAction': 'SCMP_ACT_ERRNO',
            'syscalls': [
                {'names': ['read'], 'action': 'SCMP_ACT_ALLOW'},
                {'names': ['chroot', 'mount'], 'action': 'SCMP_ACT_ERRNO'},
            ],
        }))
        private_browser_worker.chromium_seccomp_profile(self.baseline, self.profile)
        self.runtime.write_text('''#!/usr/bin/env python3
import base64, json, os, sys, time
with open(os.environ['TEST_ARGUMENTS'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1] == 'rm':
    sys.exit(0)
payload = json.loads(sys.stdin.readline())
if os.environ.get('TEST_TAKEOVER'):
    print(json.dumps({'type': 'takeover', 'reason': 'blocked',
                      'image': base64.b64encode(b'\\xff\\xd8\\xfffixture').decode()}), flush=True)
    action = json.loads(sys.stdin.readline())
    print(json.dumps({'outcome': 'failed' if action == {'type': 'cancel'} else 'uncertain'}))
    sys.exit(0)
if os.environ.get('TEST_CHALLENGE'):
    print(json.dumps({'type': 'challenge', 'count': 9,
                      'image': base64.b64encode(b'\\x89PNG\\r\\n\\x1a\\nfixture').decode()}), flush=True)
    answer = json.loads(sys.stdin.readline())
    print(json.dumps({'outcome': 'awaiting_email' if answer['tiles'] == [1, 3] else 'challenge_required'}))
    sys.exit(0)
if os.environ.get('TEST_WAIT'):
    time.sleep(2)
print(json.dumps({'outcome': os.environ.get('TEST_OUTCOME', 'awaiting_email')}))
''')
        self.runtime.chmod(0o700)

    def tearDown(self):
        self.temp.cleanup()

    def test_request_data_is_only_sent_on_stdin(self):
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log)}):
            outcome = private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                           str(self.profile))
        self.assertEqual(outcome, 'awaiting_email')
        arguments = json.loads(self.log.read_text().splitlines()[0])
        self.assertNotIn(DETAILS['listing'], arguments)
        self.assertNotIn(DETAILS['email'], arguments)
        for option in ('--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                       '--log-driver=none', '--init', '--pull=never'):
            self.assertIn(option, arguments)
        self.assertNotIn('--privileged', arguments)
        self.assertNotIn('--network=host', arguments)
        self.assertFalse(any(arg.startswith('--volume') for arg in arguments))
        self.assertIn('--network=none', arguments)
        self.assertIn('--preserve-fds=1', arguments)
        self.assertIn('--security-opt=seccomp=' + str(self.profile), arguments)

    def test_seccomp_changes_only_chroot(self):
        baseline = json.loads(self.baseline.read_text())
        profile = json.loads(self.profile.read_text())
        self.assertEqual(profile['defaultAction'], baseline['defaultAction'])
        self.assertEqual(profile['syscalls'], [
            {'names': ['read'], 'action': 'SCMP_ACT_ALLOW'},
            {'names': ['mount'], 'action': 'SCMP_ACT_ERRNO'},
            {'names': ['chroot'], 'action': 'SCMP_ACT_ALLOW'},
        ])
        self.assertEqual(self.profile.stat().st_mode & 0o777, 0o600)
        self.baseline.write_text(json.dumps({'defaultAction': 'SCMP_ACT_ALLOW', 'syscalls': []}))
        with self.assertRaises(ValueError):
            private_browser_worker.chromium_seccomp_profile(self.baseline, Path(self.temp.name) / 'bad.json')

    def test_timeout_removes_container_and_reports_uncertain(self):
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log), 'TEST_WAIT': '1'}):
            outcome = private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                           str(self.profile), timeout=0.3)
        self.assertEqual(outcome, 'uncertain')
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(calls[-1][0:2], ['rm', '--force'])
        self.assertEqual(calls[-1][-1], calls[0][calls[0].index('--name') + 1])

    def test_challenge_protocol_uses_only_validated_tile_choices(self):
        seen = []
        def solve(image, count):
            seen.append((image, count))
            return [1, 3]
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log), 'TEST_CHALLENGE': '1'}):
            outcome = private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                           str(self.profile), solver=solve)
        self.assertEqual(outcome, 'awaiting_email')
        self.assertEqual(seen, [(b'\x89PNG\r\n\x1a\nfixture', 9)])
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log), 'TEST_CHALLENGE': '1'}):
            outcome = private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                           str(self.profile), solver=lambda image, count: [99])
        self.assertEqual(outcome, 'challenge_required')

    def test_takeover_is_exchanged_with_container_without_logging_frame(self):
        seen = []
        def takeover(image, reason, deadline):
            seen.append((image, reason))
            return {'type': 'cancel'}
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log), 'TEST_TAKEOVER': '1'}):
            outcome = private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                           str(self.profile), takeover=takeover)
        self.assertEqual(outcome, 'failed')
        self.assertEqual(seen, [(base64.b64encode(b'\xff\xd8\xfffixture').decode(), 'blocked')])

    def test_worker_relays_takeover_under_claimed_job_lease(self):
        requests = []
        job = {'id': 'a' * 32, 'lease': 'b' * 64, **DETAILS}
        def post(_origin, _token, path, body, timeout=15):
            requests.append((path, body))
            if path == '/api/private-worker/claim':
                if len([item for item in requests if item[0] == path]) > 1:
                    raise KeyboardInterrupt()
                return {'job': job}
            if path.endswith('takeover-frame'):
                return {'session': 'session', 'sequence': 1}
            if path.endswith('takeover-wait'):
                return {'action': {'type': 'cancel'}}
            return {'ok': True}
        def run(_runtime, _image, _details, _profile, **kwargs):
            action = kwargs['takeover']('image', 'blocked', time.monotonic() + 60)
            self.assertEqual(action, {'type': 'cancel'})
            return 'failed'
        with patch.object(private_browser_worker, 'api_post', side_effect=post), \
                patch.object(private_browser_worker, 'run_container', side_effect=run):
            private_browser_worker.work_loop('https://example.test', 'token', 'podman',
                                             IMAGE, str(self.profile), None, 120, True)
        frame = next(body for path, body in requests if path.endswith('takeover-frame'))
        self.assertEqual((frame['id'], frame['lease'], frame['reason']), (job['id'], job['lease'], 'blocked'))
        self.assertEqual(next(body for path, body in requests if path.endswith('/finish'))['outcome'], 'failed')

    def test_local_vision_requires_bounded_json_tile_list(self):
        response = MagicMock(status=200)
        response.read.return_value = json.dumps({'response': '{"tiles":[1,3]}'}).encode()
        connection = MagicMock()
        connection.getresponse.return_value = response
        with patch.object(private_browser_worker.http.client, 'HTTPConnection', return_value=connection) as connect:
            answer = private_browser_worker.local_vision_answer(b'example-image', 9, 'local-vision', 11434)
        self.assertEqual(answer, [1, 3])
        connect.assert_called_once_with('127.0.0.1', 11434, timeout=240)
        payload = json.loads(connection.request.call_args.args[2])
        self.assertEqual(payload['format'], 'json')
        response.read.return_value = json.dumps({'response': '{"tiles":[true,99]}'}).encode()
        with patch.object(private_browser_worker.http.client, 'HTTPConnection', return_value=connection):
            self.assertEqual(private_browser_worker.local_vision_answer(b'example-image', 9, 'local-vision', 11434), [])

    def test_rejects_unpinned_image_and_untrusted_result(self):
        with self.assertRaises(ValueError):
            private_browser_worker.run_container(str(self.runtime), 'latest', DETAILS,
                                                 str(self.profile))
        with patch.dict(os.environ, {'TEST_ARGUMENTS': str(self.log), 'TEST_OUTCOME': 'removed'}):
            self.assertEqual(private_browser_worker.run_container(str(self.runtime), IMAGE, DETAILS,
                                                                 str(self.profile)), 'uncertain')


if __name__ == '__main__':
    unittest.main()
