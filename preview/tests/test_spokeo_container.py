import json
import io
import os
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pulsar'))
import spokeo_container

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


LISTING = 'https://www.spokeo.com/Example/City/CA/p12345678'
EMAIL = 'person@example.test'


class TakeoverProtocolTests(unittest.TestCase):
    def test_refresh_publishes_new_frame_and_cancel_stops(self):
        page = MagicMock()
        page.screenshot.side_effect = [b'first', b'second']
        output = io.StringIO()
        result = spokeo_container.interactive_takeover(
            page, 'challenge', io.BytesIO(b'{"type":"refresh"}\n{"type":"cancel"}\n'), output)
        self.assertFalse(result)
        frames = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(frames), 2)
        self.assertNotEqual(frames[0]['image'], frames[1]['image'])
        page.mouse.click.assert_not_called()


@unittest.skipUnless(sync_playwright, 'Playwright is not installed')
class SpokeoBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(
            headless=True, chromium_sandbox=os.environ.get('PRYVATE_TEST_CHROMIUM_SANDBOX') == '1')

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(service_workers='block')
        self.page = self.context.new_page()
        self.submissions = []
        self.verify = True
        self.change_listing = False
        self.image_challenge = False
        self.challenge_url = 'https://www.google.com/recaptcha/api2/challenge'
        self.notice = 'A confirmation email has been sent.'
        self.form_status = 200
        self.context.route('**/*', self.mock)

    def tearDown(self):
        self.context.close()

    def mock(self, route):
        url = route.request.url
        if url == spokeo_container.FORM_URL:
            if self.form_status != 200:
                route.fulfill(status=self.form_status, content_type='text/html', body='Access unavailable')
                return
            page = '''<form name="optout-form">
              <input name="url"><input name="email"><input name="recaptcha" type="hidden">
              <iframe title="reCAPTCHA" src="https://www.google.com/recaptcha/api2/anchor"></iframe>
              IMAGE_CHALLENGE
              <button type="submit">OPT OUT</button>
              </form><script>
              window.addEventListener('message', event => {
                if (event.data === 'verified') {
                  document.querySelector('[name=recaptcha]').value = 'synthetic-token';
                  CHANGE_LISTING
                }
              });
              document.querySelector('form').onsubmit = event => {
                event.preventDefault();
                const form = event.target;
                fetch('/opt_out', {method:'POST', headers:{'content-type':'application/json'},
                  body:JSON.stringify({url:form.url.value, email:form.email.value,
                    recaptcha:form.recaptcha.value})});
              };
              </script>'''.replace('IMAGE_CHALLENGE',
                                    '<iframe title="recaptcha challenge" '
                                    f'src="{self.challenge_url}"></iframe>'
                                    if self.image_challenge else '').replace('CHANGE_LISTING',
                                    "document.querySelector('[name=url]').value = 'changed';"
                                    if self.change_listing else '')
            route.fulfill(status=200, content_type='text/html', body=page)
        elif url == 'https://www.google.com/recaptcha/api2/anchor':
            action = "parent.postMessage('verified','*')" if self.verify else ''
            route.fulfill(status=200, content_type='text/html',
                          body=f'<button id="recaptcha-anchor" onclick="{action}">Verify</button>')
        elif url == self.challenge_url:
            cells = ''.join(f'<td onclick="this.classList.toggle(\'selected\')">{i}</td>' for i in range(1, 10))
            route.fulfill(status=200, content_type='text/html', body=f'''
              <div class="rc-imageselect"><p>Select tiles one and three</p>
              <table class="rc-imageselect-table-33"><tr>{cells}</tr></table></div>
              <button id="recaptcha-verify-button" onclick="
                if ([...document.querySelectorAll('td.selected')].map(x => x.textContent).join(',') === '1,3')
                  parent.postMessage('verified','*')">Verify</button>''')
        elif url == spokeo_container.SUBMIT_URL:
            self.submissions.append(route.request.post_data_json)
            route.fulfill(status=200, content_type='application/json', body=json.dumps({'notice': self.notice}))
        else:
            self.fail(f'Unexpected network request to {urlsplit(url).hostname}')

    def test_approved_form_and_confirmed_receipt(self):
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL), 'awaiting_email')
        self.assertEqual(self.submissions, [{'url': LISTING, 'email': EMAIL, 'recaptcha': 'synthetic-token'}])

    def test_changed_reviewed_details_never_submit(self):
        self.change_listing = True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL), 'failed')
        self.assertEqual(self.submissions, [])

    def test_broker_access_denied_never_submits(self):
        self.form_status = 403
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL), 'failed')
        self.assertEqual(self.submissions, [])

    def test_denied_page_is_available_for_takeover_but_never_submitted(self):
        self.form_status = 403
        seen = []
        def takeover(page, reason):
            seen.append((reason, page.locator('body').inner_text()))
            return True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=takeover), 'failed')
        self.assertEqual(seen, [('blocked', 'Access unavailable')])
        self.assertEqual(self.submissions, [])

    def test_denied_page_can_continue_after_user_navigation_to_successful_form(self):
        self.form_status = 403
        def takeover(page, reason):
            self.assertEqual(reason, 'blocked')
            self.form_status = 200
            page.goto(spokeo_container.FORM_URL)
            return True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=takeover), 'awaiting_email')
        self.assertEqual(len(self.submissions), 1)

    def test_unknown_broker_response_is_not_a_success(self):
        self.notice = 'Try again later.'
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL), 'uncertain')
        self.assertEqual(len(self.submissions), 1)

    def test_challenge_does_not_submit(self):
        self.verify = False
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL), 'challenge_required')
        self.assertEqual(self.submissions, [])

    def test_manual_challenge_requires_verification_and_unchanged_details(self):
        self.verify = False
        def verified(page, reason):
            self.assertEqual(reason, 'challenge')
            page.locator('input[name="recaptcha"]').evaluate("(el) => el.value = 'synthetic-token'")
            return True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=verified), 'awaiting_email')
        self.assertEqual(len(self.submissions), 1)

    def test_manual_challenge_cannot_submit_changed_details(self):
        self.verify = False
        def changed(page, reason):
            page.locator('input[name="recaptcha"]').evaluate("(el) => el.value = 'synthetic-token'")
            page.locator('input[name="email"]').fill('other@example.test')
            return True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=changed), 'failed')
        self.assertEqual(self.submissions, [])

    def test_manual_challenge_cannot_submit_without_verification(self):
        self.verify = False
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=lambda page, reason: True),
                         'challenge_required')
        self.assertEqual(self.submissions, [])

    def test_manual_click_cannot_bypass_submission_guard(self):
        self.verify = False
        def premature_submit(page, reason):
            page.locator('input[name="recaptcha"]').evaluate("(el) => el.value = 'synthetic-token'")
            page.locator('button[type="submit"]').click()
            page.wait_for_timeout(200)
            return False
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, takeover=premature_submit),
                         'challenge_required')
        self.assertEqual(self.submissions, [])

    def test_image_challenge_requires_broker_verification_before_submission(self):
        self.verify = False
        self.image_challenge = True
        calls = []
        def solve(image, count):
            calls.append((image[:8], count))
            return [1, 3]
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, solve), 'awaiting_email')
        self.assertEqual(calls, [(b'\x89PNG\r\n\x1a\n', 9)])
        self.assertEqual(len(self.submissions), 1)

    def test_invalid_image_answer_never_submits(self):
        self.verify = False
        self.image_challenge = True
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL, lambda image, count: [99]),
                         'challenge_required')
        self.assertEqual(self.submissions, [])

    def test_untrusted_challenge_frame_never_reaches_vision_model(self):
        self.verify = False
        self.image_challenge = True
        self.challenge_url = 'https://www.spokeo.com/fake-challenge'
        calls = []
        self.assertEqual(spokeo_container.run(self.page, LISTING, EMAIL,
                                             lambda image, count: calls.append(image) or [1, 3]),
                         'challenge_required')
        self.assertEqual(calls, [])
        self.assertEqual(self.submissions, [])


if __name__ == '__main__':
    unittest.main()
