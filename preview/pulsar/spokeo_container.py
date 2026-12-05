#!/usr/bin/env python3
"""Single Spokeo form attempt in a disposable, headless browser container."""
import json
import base64
import re
import signal
import socket
import sys
from urllib.parse import urlsplit
from private_browser_proxy import ALLOWED_HOSTS, LoopbackBridge, RunningServer, TunnelMux


FORM_URL = 'https://www.spokeo.com/optout'
SUBMIT_URL = 'https://www.spokeo.com/opt_out'


def interactive_takeover(page, reason, input_stream, output_stream):
    while True:
        image = page.screenshot(type='jpeg', quality=50, timeout=5000)
        if len(image) > 350000:
            return False
        print(json.dumps({'type': 'takeover', 'image': base64.b64encode(image).decode('ascii'),
                          'reason': reason}), file=output_stream, flush=True)
        raw_action = input_stream.readline(1025)
        if len(raw_action) > 1024 or not raw_action.endswith(b'\n'):
            return False
        action = json.loads(raw_action)
        if not isinstance(action, dict):
            return False
        if action == {'type': 'continue'}:
            return True
        if action == {'type': 'cancel'}:
            return False
        if action == {'type': 'refresh'}:
            continue
        if set(action) == {'type', 'direction'} and action['type'] == 'scroll':
            if action['direction'] not in ('up', 'down'):
                return False
            page.mouse.wheel(0, -500 if action['direction'] == 'up' else 500)
            continue
        if set(action) == {'type', 'key'} and action['type'] == 'key':
            if action['key'] not in ('Tab', 'Backspace', 'Enter', 'Escape'):
                return False
            page.keyboard.press(action['key'])
            continue
        if set(action) == {'type', 'text'} and action['type'] == 'text':
            value = action['text']
            if (not isinstance(value, str) or not 1 <= len(value) <= 128
                    or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
                           for char in value)):
                return False
            page.keyboard.insert_text(value)
            continue
        if (set(action) != {'type', 'x', 'y'} or action['type'] != 'click'
                or type(action['x']) is not int or type(action['y']) is not int
                or not 0 <= action['x'] < 1024 or not 0 <= action['y'] < 768):
            return False
        page.mouse.click(action['x'], action['y'])


def solve_image_challenge(page, solve):
    """Try a small number of grid challenges; only reCAPTCHA can verify the answer."""
    from playwright.sync_api import Error as PlaywrightError

    for _ in range(2):
        try:
            iframe = page.locator('iframe[title*="recaptcha challenge" i]')
            if iframe.count() != 1:
                return False
            handle = iframe.element_handle(timeout=5000)
            frame = handle.content_frame() if handle else None
            if not frame:
                return False
            address = urlsplit(frame.url)
            if (address.scheme != 'https' or address.hostname not in
                    ('www.google.com', 'google.com', 'www.recaptcha.net', 'recaptcha.net')
                    or address.port not in (None, 443) or not address.path.startswith('/recaptcha/')):
                return False
            challenge = frame.locator('.rc-imageselect')
            challenge.wait_for(state='visible', timeout=5000)
            tiles = challenge.locator('table.rc-imageselect-table-33 td, table.rc-imageselect-table-44 td')
            count = tiles.count()
            if count not in (9, 16):
                return False
            image = challenge.screenshot(timeout=5000)
            if frame.url != address.geturl():
                return False
            selected = solve(image, count)
            if (not isinstance(selected, list) or not selected or len(selected) > count
                    or any(type(i) is not int or i < 1 or i > count for i in selected)
                    or len(set(selected)) != len(selected)):
                return False
            for index in selected:
                tiles.nth(index - 1).click(timeout=3000)
            frame.locator('#recaptcha-verify-button').click(timeout=3000)
            try:
                page.wait_for_function(
                    '() => Boolean(document.querySelector(\'form[name="optout-form"] input[name="recaptcha"]\')?.value)',
                    timeout=5000)
                return True
            except PlaywrightError:
                pass
        except (PlaywrightError, ValueError):
            return False
    return False


def run(page, listing, email, solve=None, takeover=None):
    """Return a fixed outcome; the caller must already have approved the exact values."""
    from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

    allow_submission = False
    attempted = False
    navigation = {}

    def observe_navigation(response):
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            navigation.update(url=response.url, status=response.status)

    page.on('response', observe_navigation)

    def guard(route):
        nonlocal allow_submission, attempted
        request = route.request
        try:
            parts = urlsplit(request.url)
            host = parts.hostname
            port = parts.port
        except ValueError:
            route.abort()
            return
        if (parts.scheme != 'https' or host not in ALLOWED_HOSTS or parts.username or parts.password
                or port not in (None, 443)):
            route.abort()
            return
        if host in ('www.spokeo.com', 'spokeo.com') and request.method != 'GET':
            allowed = False
            if request.url == SUBMIT_URL and request.method == 'POST' and allow_submission:
                try:
                    body = request.post_data_json
                    allowed = (isinstance(body, dict) and body.get('url') == listing
                               and body.get('email') == email and isinstance(body.get('recaptcha'), str)
                               and bool(body['recaptcha']))
                except (ValueError, PlaywrightError):
                    allowed = False
            if not allowed:
                route.abort()
                return
            allow_submission = False
            attempted = True
        elif request.method not in ('GET', 'POST'):
            route.abort()
            return
        route.fallback()

    page.context.route('**/*', guard)
    try:
        response = page.goto(FORM_URL, wait_until='domcontentloaded', timeout=30000)
        if response is None or not response.ok:
            if (response is None or response.status != 403 or not takeover
                    or not takeover(page, 'blocked') or page.url != FORM_URL
                    or navigation != {'url': FORM_URL, 'status': 200}):
                return 'failed'
        form = page.locator('form[name="optout-form"]')
        form.scroll_into_view_if_needed(timeout=15000)
        form.locator('input[name="url"]').fill(listing)
        form.locator('input[name="email"]').fill(email)
        checkbox = page.frame_locator('iframe[title="reCAPTCHA"]').locator('#recaptcha-anchor')
        checkbox.click(timeout=20000)
        try:
            page.wait_for_function(
                '() => Boolean(document.querySelector(\'form[name="optout-form"] input[name="recaptcha"]\')?.value)',
                timeout=15000)
        except PlaywrightTimeout:
            if solve is None or not solve_image_challenge(page, solve):
                if not takeover or not takeover(page, 'challenge'):
                    return 'challenge_required'
                if not form.locator('input[name="recaptcha"]').input_value():
                    return 'challenge_required'
        if (form.locator('input[name="url"]').input_value() != listing
                or form.locator('input[name="email"]').input_value() != email):
            return 'failed'
        allow_submission = True
        try:
            with page.expect_response(lambda response: response.url == SUBMIT_URL
                                      and response.request.method == 'POST', timeout=20000) as waiting:
                form.locator('button[type="submit"]').click(timeout=5000)
            response = waiting.value
            if not attempted or not response.ok:
                return 'uncertain' if attempted else 'failed'
            body = response.json()
            notice = body.get('notice') if isinstance(body, dict) else None
            if (isinstance(notice, str) and re.search(r'\bemail\b', notice, re.I)
                    and re.search(r'\b(?:sent|emailed)\b', notice, re.I)
                    and not re.search(r'\b(?:not|unable|failed|error)\b', notice, re.I)):
                return 'awaiting_email'
            return 'uncertain'
        except (PlaywrightError, ValueError):
            return 'uncertain' if attempted else 'failed'
        finally:
            allow_submission = False
    except PlaywrightError:
        return 'uncertain' if attempted else 'failed'


def main():
    from playwright.sync_api import sync_playwright

    signal.alarm(10)
    try:
        raw = sys.stdin.buffer.readline(8194)
        if len(raw) > 8193 or not raw.endswith(b'\n'):
            raise ValueError()
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {'listing', 'email', 'solve_challenge', 'timeout_seconds', 'takeover'}
                or not all(isinstance(data[key], str) for key in ('listing', 'email'))
                or type(data['solve_challenge']) is not bool or type(data['takeover']) is not bool
                or type(data['timeout_seconds']) is not int
                or not 20 <= data['timeout_seconds'] <= 600):
            raise ValueError()
        signal.alarm(data['timeout_seconds'])

        def solve(image, count):
            if len(image) > 524288:
                return []
            print(json.dumps({'type': 'challenge', 'image': base64.b64encode(image).decode('ascii'),
                              'count': count}), flush=True)
            answer = sys.stdin.buffer.readline(1025)
            if len(answer) > 1024 or not answer.endswith(b'\n'):
                raise ValueError()
            result = json.loads(answer)
            return result.get('tiles') if isinstance(result, dict) else []

        def takeover(page, reason):
            return interactive_takeover(page, reason, sys.stdin.buffer, sys.stdout)

        with TunnelMux(socket.socket(fileno=3)) as mux, \
                RunningServer(LoopbackBridge(('127.0.0.1', 0), mux)) as bridge:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True, chromium_sandbox=True,
                    proxy={'server': f'http://127.0.0.1:{bridge.server_address[1]}'})
                try:
                    context = browser.new_context(service_workers='block', viewport={'width': 1024, 'height': 768})
                    try:
                        outcome = run(context.new_page(), data['listing'], data['email'],
                                      solve if data['solve_challenge'] else None,
                                      takeover if data['takeover'] else None)
                    finally:
                        context.close()
                finally:
                    browser.close()
        print(json.dumps({'outcome': outcome}), flush=True)
    except (ValueError, OSError):
        print(json.dumps({'outcome': 'failed'}), flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
