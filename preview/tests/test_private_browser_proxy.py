import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pulsar'))
import private_browser_proxy as proxy
from private_browser_worker import chromium_seccomp_profile


class ProxyTests(unittest.TestCase):
    def test_only_public_dns_answers_are_usable(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
                   for ip in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '224.0.0.1', '8.8.8.8')]
        answers.append((socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('::ffff:127.0.0.1', 443, 0, 0)))
        with patch.object(proxy.socket, 'getaddrinfo', return_value=answers):
            self.assertEqual([row[3][0] for row in proxy.public_addresses('www.spokeo.com')], ['8.8.8.8'])

    def test_only_exact_https_tunnels_are_allowed(self):
        requests = [
            b'GET http://www.spokeo.com/ HTTP/1.1\r\n\r\n',
            b'CONNECT www.spokeo.com:80 HTTP/1.1\r\n\r\n',
            b'CONNECT www.spokeo.com.evil.test:443 HTTP/1.1\r\n\r\n',
            b'CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n',
            b'CONNECT localhost:443 HTTP/1.1\r\n\r\n',
            b'CONNECT www.spokeo.com:443 HTTP/1.1\r\nX: ' + b'x' * 8192,
        ]
        with patch.object(proxy, 'connect_public') as connect:
            for request in requests:
                client, server = socket.socketpair()
                try:
                    client.sendall(request)
                    client.shutdown(socket.SHUT_WR)
                    proxy.handle_connect(server)
                finally:
                    client.close()
                    server.close()
            connect.assert_not_called()

    def test_allowed_tunnel_preserves_buffered_bytes(self):
        client, server = socket.socketpair()
        upstream, destination = socket.socketpair()
        try:
            client.sendall(b'CONNECT www.spokeo.com:443 HTTP/1.1\r\nHost: www.spokeo.com\r\n\r\nsynthetic')
            with patch.object(proxy, 'connect_public', return_value=upstream) as connect, \
                    patch.object(proxy, 'relay'):
                proxy.handle_connect(server)
            connect.assert_called_once_with('www.spokeo.com')
            self.assertEqual(client.recv(256), b'HTTP/1.1 200 Connection Established\r\n\r\n')
            self.assertEqual(destination.recv(256), b'synthetic')
        finally:
            client.close()
            server.close()
            destination.close()


@unittest.skipUnless(os.environ.get('PIP_TEST_BROWSER_IMAGE') and os.environ.get('PIP_TEST_SECCOMP_BASELINE'),
                     'Set the image and seccomp baseline to run the offline Podman integration test')
class ContainerProxyTests(unittest.TestCase):
    def test_networkless_container_reaches_only_proxy(self):
        image = os.environ['PIP_TEST_BROWSER_IMAGE']
        baseline = os.environ['PIP_TEST_SECCOMP_BASELINE']
        with tempfile.TemporaryDirectory(prefix='pryvate-proxy-test-') as directory:
            profile = str(Path(directory) / 'seccomp.json')
            chromium_seccomp_profile(baseline, profile)
            def echo(_host):
                upstream, destination = socket.socketpair()
                def serve():
                    with destination:
                        destination.sendall(destination.recv(64))
                threading.Thread(target=serve, daemon=True).start()
                return upstream
            code = '''
import socket
from private_browser_proxy import LoopbackBridge, RunningServer, TunnelMux
try:
    socket.create_connection(('8.8.8.8', 443), timeout=1)
    raise AssertionError('direct external network is reachable')
except OSError:
    pass
with TunnelMux(socket.socket(fileno=3)) as mux, RunningServer(LoopbackBridge(('127.0.0.1', 0), mux)) as bridge:
    with socket.create_connection(bridge.server_address, timeout=5) as s:
        s.sendall(b'CONNECT www.spokeo.com:443 HTTP/1.1\\r\\n\\r\\n')
        assert b'200' in s.recv(256)
        s.sendall(b'synthetic')
        assert s.recv(64) == b'synthetic'
    with socket.create_connection(bridge.server_address, timeout=5) as s:
        s.sendall(b'CONNECT 169.254.169.254:443 HTTP/1.1\\r\\n\\r\\n')
        assert not s.recv(256)
from playwright.sync_api import sync_playwright
import spokeo_container
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, chromium_sandbox=True)
    try:
        context = browser.new_context(service_workers='block', viewport={'width': 1024, 'height': 768})
        page = context.new_page()
        context.route('**/*', lambda route: route.fulfill(status=403, body='Synthetic access denied'))
        seen = []
        def takeover(page, reason):
            seen.append((reason, page.locator('body').inner_text()))
            return False
        outcome = spokeo_container.run(page, 'https://www.spokeo.com/Example/City/CA/p12345678',
                                       'person@example.test', takeover=takeover)
        assert outcome == 'failed' and seen == [('blocked', 'Synthetic access denied')]
        context.close()
    finally:
        browser.close()
'''
            command = ['podman', 'run', '--rm', '--pull=never', '--init', '--network=none',
                       '--userns=keep-id:uid=1000,gid=1000',
                       '--preserve-fds=1', '--read-only',
                       '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m', '--cap-drop=ALL',
                       '--security-opt=no-new-privileges', '--security-opt=seccomp=' + profile,
                       '--pids-limit=256', '--memory=1g', '--cpus=1', '--user=1000:1000',
                       '--shm-size=256m', '--log-driver=none', '--entrypoint', 'python', image, '-c', code]
            parent, child = socket.socketpair()
            launcher = str(Path(__file__).resolve().parents[1] / 'pulsar' / 'private_browser_fd.py')
            try:
                with patch.object(proxy, 'connect_public', side_effect=echo), proxy.TunnelMux(parent, proxy.handle_connect):
                    process = subprocess.Popen([sys.executable, launcher, str(child.fileno()), *command],
                                               pass_fds=(child.fileno(),))
                    child.close()
                    self.assertEqual(process.wait(timeout=60), 0)
            finally:
                child.close()


if __name__ == '__main__':
    unittest.main()
