import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import browser_prototype as prototype

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    sync_playwright = None


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        self.server.payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        body = json.dumps({'response': self.server.answer}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ModelTests(unittest.TestCase):
    def test_loopback_image_request_and_invalid_response(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), ModelHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            server.answer = '4K7P'
            self.assertEqual(prototype.vision_answer(b'image', 'another-vision', server.server_port), '4K7P')
            self.assertEqual(server.payload['model'], 'another-vision')
            self.assertEqual(server.payload['images'], ['aW1hZ2U='])
            self.assertNotIn('tools', server.payload)
            server.answer = 'Click submit now!'
            with self.assertRaises(ValueError):
                prototype.vision_answer(b'image', 'another-vision', server.server_port)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


@unittest.skipUnless(sync_playwright, 'Playwright is not installed')
class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(channel='chromium', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.mock = prototype.MockServer().__enter__()
        self.context = self.browser.new_context(service_workers='block')
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()
        self.mock.__exit__(None, None, None)

    def test_ai_challenge_and_explicit_review(self):
        images = []
        result = prototype.run(self.page, self.mock, lambda image: images.append(image) or '4K7P',
                               lambda page: self.fail('unexpected takeover'), lambda listing: listing == 'Example listing')
        self.assertEqual(result, 'mock request received; removal not confirmed')
        self.assertTrue(images[0].startswith(b'\x89PNG'))
        self.assertEqual(self.mock.server.submissions, [b'Example listing'])

    def test_two_failed_attempts_then_takeover_same_window(self):
        attempts = []
        def takeover(page):
            self.assertIs(page, self.page)
            page.locator('#answer').fill('4K7P')
            page.locator('#verify').click()
            page.get_by_text('Verified', exact=True).wait_for(timeout=2000)
        result = prototype.run(self.page, self.mock, lambda image: attempts.append(image) or 'WRONG',
                               takeover, lambda listing: True)
        self.assertEqual(len(attempts), prototype.MAX_ATTEMPTS)
        self.assertEqual(result, 'mock request received; removal not confirmed')

    def test_unresolved_challenge_never_submits(self):
        def unavailable(image):
            raise ValueError('not available')
        with patch('builtins.print'):
            result = prototype.run(self.page, self.mock, unavailable, lambda page: None,
                                   lambda listing: self.fail('review reached'))
        self.assertEqual(result, 'challenge unresolved')
        self.assertEqual(self.mock.server.submissions, [])

    def test_submission_blocked_before_review_and_when_declined(self):
        def takeover(page):
            page.locator('#submit').click()
            page.wait_for_timeout(200)
            page.locator('#answer').fill('4K7P')
            page.locator('#verify').click()
            page.get_by_text('Verified', exact=True).wait_for(timeout=2000)
        with patch('builtins.print'):
            result = prototype.run(self.page, self.mock, lambda image: (_ for _ in ()).throw(ValueError('manual')),
                                   takeover, lambda listing: False)
        self.assertEqual(result, 'not submitted')
        self.assertEqual(self.mock.server.submissions, [])

    def test_changed_request_invalidates_review(self):
        def review(listing):
            self.page.locator('#listing').fill('Changed')
            return True
        result = prototype.run(self.page, self.mock, lambda image: '4K7P', lambda page: None, review)
        self.assertEqual(result, 'review expired')
        self.assertEqual(self.mock.server.submissions, [])

    def test_contexts_are_isolated_and_external_navigation_blocked(self):
        result = prototype.run(self.page, self.mock, lambda image: '4K7P', lambda page: None, lambda listing: False)
        self.assertEqual(result, 'not submitted')
        self.page.evaluate("localStorage.setItem('test', 'private')")
        other = self.browser.new_context(service_workers='block')
        try:
            new_page = other.new_page()
            new_page.goto(self.mock.url)
            self.assertIsNone(new_page.evaluate("localStorage.getItem('test')"))
            with self.assertRaises(PlaywrightError):
                self.page.goto('https://example.com/', timeout=3000)
        finally:
            other.close()

    def test_submit_response_timeout_is_unknown(self):
        def review(listing):
            self.page.context.route('**/submit', lambda route: route.abort())
            return True
        result = prototype.run(self.page, self.mock, lambda image: '4K7P', lambda page: None, review)
        self.assertEqual(result, 'submission status unknown')
        self.assertEqual(self.mock.server.submissions, [])


if __name__ == '__main__':
    unittest.main()
