#!/usr/bin/env python3
"""Runs only the fixed local browser mock from the authenticated Pip queue."""
import http.client
import json
import os
import socket
import ssl
import stat
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import browser_prototype as prototype


class UnixAPIConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self.path = path

    def connect(self):
        directory = os.lstat(os.path.dirname(self.path))
        endpoint = os.lstat(self.path)
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077 or not stat.S_ISSOCK(endpoint.st_mode)
                or endpoint.st_uid != os.getuid() or endpoint.st_mode & 0o077):
            raise ValueError('Private API socket and directory must be owned and private.')
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(self.timeout)
            self.sock.connect(self.path)
        except BaseException:
            self.sock.close()
            self.sock = None
            raise


def api_connection(origin, timeout, socket_path=None):
    if socket_path is not None:
        if not os.path.isabs(socket_path) or '\0' in socket_path:
            raise ValueError('Private API socket path must be absolute.')
        return UnixAPIConnection(socket_path, timeout)
    parsed = urlsplit(origin)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('PIP_API_ORIGIN must be an HTTPS origin.')
    return http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=timeout,
                                       context=ssl.create_default_context())


def api_post(origin, token, path, data, timeout=15, socket_path=None):
    conn = api_connection(origin, timeout, socket_path=socket_path)
    try:
        conn.request('POST', path, json.dumps(data).encode(),
                     {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        raw = response.read(8193)
        if response.status != 200 or len(raw) > 8192:
            raise RuntimeError('Pip queue API request failed.')
        result = json.loads(raw.decode('utf-8'))
        if not isinstance(result, dict):
            raise RuntimeError('Pip queue API returned invalid data.')
        return result
    except (OSError, TimeoutError, http.client.HTTPException, UnicodeError, json.JSONDecodeError):
        raise RuntimeError('Pip queue API is unavailable.') from None
    finally:
        conn.close()


def run_job(origin, token, job_id, model, ollama_port, vision_timeout):
    from playwright.sync_api import sync_playwright

    phase = 'starting local mock'

    def answer_challenge(image):
        nonlocal phase
        phase = 'reading local mock challenge'
        return prototype.vision_answer(image, model, ollama_port, vision_timeout)

    def wait_for_approval(listing):
        nonlocal phase
        del listing
        phase = 'requesting owner review'
        api_post(origin, token, '/api/worker/await-review', {'id': job_id})
        print(f'Mock job {job_id} is awaiting review in Pryvate. noVNC is available on Pulsar.', flush=True)
        phase = 'waiting for owner review'
        deadline = time.monotonic() + 20 * 60
        while time.monotonic() < deadline:
            decision = api_post(origin, token, '/api/worker/decision', {'id': job_id})['decision']
            if decision == 'approved':
                phase = 'performing approved local mock submission'
                return True
            if decision == 'rejected':
                return False
            time.sleep(2)
        return False

    def human_takeover(page):
        nonlocal phase
        phase = 'waiting for local challenge verification'
        print('Mock challenge needs human input in the noVNC browser on Pulsar.', flush=True)
        deadline = time.monotonic() + 5 * 60
        while time.monotonic() < deadline:
            if page.locator('#status').inner_text() == 'Verified':
                return
            page.wait_for_timeout(1000)

    result = 'mock run failed'
    try:
        phase = 'starting local mock server and browser'
        with prototype.MockServer() as mock, sync_playwright() as playwright:
            phase = 'launching isolated Chromium'
            browser = playwright.chromium.launch(headless=False)
            try:
                context = browser.new_context()
                try:
                    page = context.new_page()
                    phase = 'running local mock browser flow'
                    result = prototype.run(
                        page, mock,
                        answer_challenge,
                        human_takeover, wait_for_approval,
                    )
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as exc:
        print(f'Pip mock browser job failed during {phase} ({type(exc).__name__}); details omitted.',
              file=sys.stderr, flush=True)
    finally:
        api_post(origin, token, '/api/worker/finish', {
            'id': job_id, 'success': result == 'mock request received; removal not confirmed',
        })


def main():
    origin = os.environ.get('PIP_API_ORIGIN', '')
    token = os.environ.get('PIP_WORKER_TOKEN', '')
    model = os.environ.get('PIP_VISION_MODEL', prototype.MODEL)
    try:
        ollama_port = int(os.environ.get('PIP_OLLAMA_PORT', '11434'))
        vision_timeout = int(os.environ.get('PIP_VISION_TIMEOUT', '90'))
    except ValueError:
        raise ValueError('PIP_OLLAMA_PORT and PIP_VISION_TIMEOUT must be integers.') from None
    if len(token) < 32:
        raise ValueError('PIP_WORKER_TOKEN must contain at least 32 characters.')
    if not 1 <= ollama_port <= 65535 or not 10 <= vision_timeout <= 600:
        raise ValueError('Ollama port or vision timeout is outside the supported range.')
    api_connection(origin, 5).close()
    print('Pip Pulsar worker is connected; only the local mock page is enabled.', flush=True)
    while True:
        try:
            job = api_post(origin, token, '/api/worker/claim', {})
            if job.get('job') is None:
                time.sleep(5)
                continue
            job_id = job['job'].get('id') if isinstance(job['job'], dict) else None
            if not isinstance(job_id, str) or len(job_id) != 32:
                raise RuntimeError('Pip queue returned an invalid job.')
            run_job(origin, token, job_id, model, ollama_port, vision_timeout)
        except KeyboardInterrupt:
            return
        except Exception:
            print('Pip Pulsar worker could not reach the queue; retrying shortly.', file=sys.stderr, flush=True)
            time.sleep(10)


if __name__ == '__main__':
    main()
