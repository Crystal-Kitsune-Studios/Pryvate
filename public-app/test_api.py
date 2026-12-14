import http.client
import base64
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import api
from mail_connect import MailConnections
from mail_oauth import OAuthError
from mail_vault import MailVault
from followups import FollowUps

USER = 'a4048df0-99a7-42e5-bb47-a9f963680c78'
OTHER_USER = '6cc4b2e8-e3bc-42e8-90d2-8e27eadf86ee'


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


class Opener:
    def __init__(self, payload): self.payload = payload; self.request = None
    def open(self, request, timeout):
        self.request = request
        if isinstance(self.payload, Exception): raise self.payload
        return Response(json.dumps(self.payload).encode())


class AuthOpener:
    def __init__(self, user, authorized):
        self.payloads = iter((user, authorized))
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        payload = next(self.payloads)
        if isinstance(payload, Exception):
            raise payload
        return Response(json.dumps(payload).encode())


class AuthTests(unittest.TestCase):
    def test_verify_uses_supabase_and_requires_confirmed_user(self):
        opener = AuthOpener({'id': USER, 'email_confirmed_at': '2026-01-01'}, True)
        self.assertEqual(api.verify_user('https://example.supabase.co', 'sb_publishable_test', 'header.payload.signature', opener), USER)
        self.assertEqual(opener.requests[0].full_url, 'https://example.supabase.co/auth/v1/user')
        self.assertEqual(opener.requests[1].full_url, 'https://example.supabase.co/rest/v1/rpc/pryvate_mfa_authorized')
        self.assertEqual(opener.requests[1].get_header('Authorization'), 'Bearer header.payload.signature')
        self.assertIsNone(api.verify_user('https://example.supabase.co', 'key', 'token', Opener({'id': USER})))
        self.assertIsNone(api.verify_user('https://example.supabase.co', 'key', 'bad token', opener))

    def test_mfa_authorization_fails_closed(self):
        user = {'id': USER, 'email_confirmed_at': '2026-01-01'}
        self.assertIsNone(api.verify_user('https://example.supabase.co', 'key', 'token', AuthOpener(user, False)))
        for result in (None, {}, URLError('offline')):
            with self.assertRaises(api.AuthUnavailable):
                api.verify_user('https://example.supabase.co', 'key', 'token', AuthOpener(user, result))

    def test_deletion_requires_fresh_password_and_fresh_mfa_when_used(self):
        user = {'id': USER, 'email_confirmed_at': '2026-01-01'}
        now = 1000000

        def verify(claims, authorized=True):
            payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
            return api.verify_fresh_deletion_user('https://example.supabase.co', 'key',
                                                  f'header.{payload}.signature',
                                                  AuthOpener(user, authorized), now=now)

        password = {'method': 'password', 'timestamp': now}
        totp = {'method': 'totp', 'timestamp': now}
        claims = {'sub': USER, 'aal': 'aal1', 'amr': [password]}
        self.assertEqual(verify(claims), USER)
        self.assertIsNone(verify(claims, False))
        self.assertEqual(verify(claims | {'aal': 'aal2', 'amr': [password, totp]}), USER)
        for invalid in (
                claims | {'sub': OTHER_USER},
                claims | {'amr': [{'method': 'password', 'timestamp': now - 301}]},
                claims | {'amr': [{'method': 'password', 'timestamp': now + 31}]},
                claims | {'amr': [{'method': 'password', 'timestamp': True}]},
                claims | {'amr': [{'method': 'otp', 'timestamp': now}]},
                claims | {'aal': 'aal2'},
                claims | {'aal': 'aal2', 'amr': [password, {'method': 'totp', 'timestamp': now - 301}]},
                claims | {'aal': 'aal3'},
                claims | {'amr': None}):
            with self.subTest(claims=invalid):
                self.assertIsNone(verify(invalid))

    def test_deletion_freshness_requires_supabase_verification(self):
        token = 'header.eyJzdWIiOiJub3QtYS11c2VyIn0.signature'
        with self.assertRaises(api.AuthUnavailable):
            api.verify_fresh_deletion_user('https://example.supabase.co', 'key', token, Opener(URLError('offline')))
        self.assertIsNone(api.verify_fresh_deletion_user(
            'https://example.supabase.co', 'key', token,
            Opener(HTTPError('https://example.supabase.co', 401, 'no', {}, None))))

    def test_invalid_token_and_auth_service_failure_differ(self):
        unauthorized = HTTPError('https://example.supabase.co', 401, 'no', {}, None)
        self.assertIsNone(api.verify_user('https://example.supabase.co', 'key', 'token', Opener(unauthorized)))
        with self.assertRaises(api.AuthUnavailable):
            api.verify_user('https://example.supabase.co', 'key', 'token', Opener(URLError('offline')))

    def test_checklist_ownership_uses_user_bearer_and_rls(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        opener = Opener([{'id': entry}])
        self.assertTrue(api.owns_checklist('https://example.supabase.co', 'key', 'user-token', entry, opener))
        self.assertEqual(opener.request.get_header('Authorization'), 'Bearer user-token')
        self.assertFalse(api.owns_checklist('https://example.supabase.co', 'key', 'user-token', entry, Opener([])))
        with self.assertRaises(ValueError):
            api.owns_checklist('https://example.supabase.co', 'key', 'user-token', 'not-an-id', opener)

    def test_shared_entry_uses_rls_and_rejects_malformed_provider_data(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        row = {'id': entry, 'broker': 'Whitepages', 'listing_url': 'https://whitepages.com/name/Example/Place'}
        opener = Opener([row])
        self.assertEqual(api.shared_checklist_entry('https://example.supabase.co', 'key', 'user-token', entry, opener), row)
        self.assertEqual(opener.request.get_header('Authorization'), 'Bearer user-token')
        self.assertIsNone(api.shared_checklist_entry('https://example.supabase.co', 'key', 'user-token', entry, Opener([])))
        with self.assertRaises(api.AuthUnavailable):
            api.shared_checklist_entry('https://example.supabase.co', 'key', 'user-token', entry, Opener([row | {'id': USER}]))

    def test_mark_checklist_submitted_uses_owner_token_and_only_updates_status(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        opener = Opener([{'id': entry}])
        self.assertTrue(api.mark_checklist_submitted('https://example.supabase.co', 'key', 'user-token', entry, opener))
        self.assertEqual(opener.request.get_method(), 'PATCH')
        self.assertEqual(opener.request.get_header('Authorization'), 'Bearer user-token')
        payload = json.loads(opener.request.data)
        self.assertEqual(payload['status'], 'submitted')
        self.assertEqual(datetime.fromisoformat(payload['updated_at']).utcoffset().total_seconds(), 0)
        self.assertEqual(parse_qs(urlsplit(opener.request.full_url).query)['id'], ['eq.' + entry])
        self.assertFalse(api.mark_checklist_submitted(
            'https://example.supabase.co', 'key', 'user-token', entry, Opener([])))

    def test_rejects_bad_configuration(self):
        settings = {'project': 'https://example.supabase.co', 'key': 'sb_publishable_test',
                    'origin': 'https://app.example.test', 'tavily_key': 'test', 'quota': None}
        for overrides in ({'project': 'http://example.supabase.co'}, {'key': 'sb_secret_test'},
                          {'origin': 'http://app.example.test'}, {'tavily_key': ''}):
            with self.assertRaises(ValueError):
                api.PublicServer(('127.0.0.1', 0), api.Handler, **(settings | overrides))


class AccountActivityTests(unittest.TestCase):
    def test_deletion_waits_for_existing_requests_and_blocks_new_ones(self):
        activity = api.AccountActivity()
        self.assertTrue(activity.enter(USER))
        self.assertTrue(activity.enter(USER))
        self.assertFalse(activity.begin_deletion(USER))
        activity.leave(USER)
        self.assertFalse(activity.begin_deletion(USER))
        activity.leave(USER)
        self.assertTrue(activity.begin_deletion(USER))
        self.assertFalse(activity.enter(USER))
        self.assertTrue(activity.enter(OTHER_USER))
        activity.leave(OTHER_USER)
        activity.end_deletion(USER, seal=False)
        self.assertTrue(activity.enter(USER))
        activity.leave(USER)

    def test_completed_or_uncertain_deletion_blocks_late_verified_requests(self):
        activity = api.AccountActivity()
        self.assertTrue(activity.begin_deletion(USER))
        activity.end_deletion(USER, seal=True)
        self.assertFalse(activity.enter(USER))
        self.assertFalse(activity.begin_deletion(USER))
        self.assertTrue(activity.enter(OTHER_USER))
        activity.leave(OTHER_USER)


class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.server = api.PublicServer(('127.0.0.1', 0), api.Handler,
                                     project='https://example.supabase.co', key='sb_publishable_test',
                                     origin='https://app.example.test', tavily_key='test',
                                     quota=api.DailyQuota(os.path.join(cls.tempdir.name, 'usage.sqlite')),
                                     verify=lambda project, key, token: USER if token == 'valid' else (OTHER_USER if token == 'other' else None))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.tempdir.cleanup()

    def post(self, path, body, token='valid', origin='https://app.example.test', extra_headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {'Origin': origin, 'Content-Type': 'application/json'}
        if token is not None: headers['Authorization'] = 'Bearer ' + token
        if extra_headers: headers.update(extra_headers)
        conn.request('POST', path, json.dumps(body), headers)
        response = conn.getresponse(); result = response.status, json.loads(response.read()); conn.close()
        return result

    def setUp(self):
        self.server.rate.clear()
        self.server.account_activity = api.AccountActivity()
        self.server.account_deletion = None
        self.server.deletion_users = frozenset({USER})
        self.server.verify_deletion = api.verify_fresh_deletion_user
        os.unlink(self.server.quota.path)
        self.server.quota = api.DailyQuota(self.server.quota.path)
        self.server.mail = None
        self.server.monitor = None
        self.server.admin = None
        self.server.followups = None
        self.server.shared = None
        self.server.browser_jobs = None
        self.server.worker_token = None
        self.server.browser_users = frozenset()
        self.server.private_browser_jobs = None
        self.server.private_worker_token = None
        self.server.private_browser_users = frozenset()
        self.server.private_takeovers = None
        self.server.shared_monitor = None
        self.server.shared_listing_monitor = None
        self.server.weekly_search = None
        self.server.weekly_monitor = None
        self.server.breach_monitor = None
        self.server.breach_worker = None
        self.server.get_shared_entry = api.shared_checklist_entry
        self.server.verify_checklist = api.owns_checklist

    def test_account_deletion_requires_fresh_auth_and_exclusive_activity(self):
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'})[0], 404)
        deleted = []
        self.server.account_deletion = SimpleNamespace(delete=lambda user: deleted.append(user))
        self.server.verify_deletion = lambda _p, _k, token: USER if token == 'fresh' else None
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}, token='valid')[0], 401)
        self.server.verify_deletion = lambda _p, _k, token: OTHER_USER if token == 'other' else (USER if token == 'fresh' else None)
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}, token='other')[0], 403)
        self.assertFalse(self.post('/api/features', {}, token='other')[1]['account_deletion'])
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'no'}, token='fresh')[0], 400)
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}, token='fresh',
                                   origin='https://evil.example')[0], 403)
        self.assertTrue(self.server.account_activity.enter(USER))
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}, token='fresh')[0], 409)
        self.server.account_activity.leave(USER)
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}, token='fresh'),
                         (200, {'deleted': True}))
        self.assertEqual(deleted, [USER])
        self.assertEqual(self.post('/api/features', {}, token='valid')[0], 409)
        self.assertEqual(self.post('/api/features', {}, token='other')[0], 200)

    def test_uncertain_deletion_blocks_late_requests(self):
        from account_deletion import DeletionUncertain

        def fail(_user):
            raise DeletionUncertain('unknown')

        self.server.account_deletion = SimpleNamespace(delete=fail)
        self.server.verify_deletion = lambda *_: USER
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'})[0], 503)
        self.assertEqual(self.post('/api/features', {})[0], 409)

    def test_blocked_deletion_allows_user_to_retry(self):
        from account_deletion import DeletionBusy

        def busy(_user):
            raise DeletionBusy('Disconnect your mailbox.')

        self.server.account_deletion = SimpleNamespace(delete=busy)
        self.server.verify_deletion = lambda *_: USER
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'})[0], 409)
        self.assertEqual(self.post('/api/features', {})[0], 200)

    def test_deletion_cannot_race_an_inflight_search(self):
        started = threading.Event()
        release = threading.Event()
        result = []
        deleted = []
        self.server.account_deletion = SimpleNamespace(delete=lambda user: deleted.append(user))
        self.server.verify_deletion = lambda *_: USER

        def search(*args, **kwargs):
            started.set()
            release.wait(5)
            return api.pipbot.SearchResults([], None, 0)

        def send_search():
            result.append(self.post('/api/search', {
                'provider': 'tavily', 'name': 'Example', 'place': 'City',
                'broker': 'spokeo', 'consent': True, 'review': True,
            }))

        with patch.object(api.pipbot, 'search_tavily', side_effect=search):
            thread = threading.Thread(target=send_search)
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'})[0], 409)
                self.assertEqual(deleted, [])
            finally:
                release.set()
                thread.join(5)
            self.assertEqual(result[0][0], 200)
            self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'})[0], 200)
            self.assertEqual(deleted, [USER])

    def test_deletion_endpoint_cleans_local_data_after_identity_deletion(self):
        from account_deletion import AccountDeletion, DeletionJournal
        from shared_requests import SharedRequests
        path = os.path.join(self.tempdir.name, f'deletion-{time.time_ns()}')
        os.mkdir(path, 0o700)
        requests = SharedRequests(os.path.join(path, 'shared.sqlite'), b's' * 32)
        self.addCleanup(requests.close)
        profile = {'names': ['Example'], 'locations': [], 'addresses': []}
        requests.save_profile(USER, profile)
        requests.save_profile(OTHER_USER, profile)
        self.server.shared = SimpleNamespace(requests=requests, allowed_users={USER, OTHER_USER})
        journal = DeletionJournal(os.path.join(path, 'journal.sqlite'))
        deleted = []
        self.server.account_deletion = AccountDeletion(
            self.server, journal, SimpleNamespace(delete=lambda user: deleted.append(user)))
        self.server.verify_deletion = lambda *_: USER
        self.assertEqual(self.post('/api/account/delete', {'confirm': 'DELETE'}), (200, {'deleted': True}))
        self.assertEqual(deleted, [USER])
        self.assertIsNone(requests.get_profile(USER))
        self.assertEqual(requests.get_profile(OTHER_USER), profile)
        self.assertEqual(journal.pending(), [])

    def test_late_private_worker_frame_cannot_recreate_deleted_data(self):
        from account_deletion import AccountDeletion, DeletionJournal
        from private_browser_jobs import PrivateBrowserJobs
        path = os.path.join(self.tempdir.name, f'deletion-frame-{time.time_ns()}')
        os.mkdir(path, 0o700)
        jobs = PrivateBrowserJobs(os.path.join(path, 'private.sqlite'), b'p' * 32)
        self.server.private_browser_jobs = jobs
        self.server.private_worker_token = 'p' * 48
        self.server.private_takeovers = api.Takeovers()
        job = jobs.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        jobs.review(USER, job['id'], job['revision'], True)
        claimed = jobs.claim()
        image = base64.b64encode(b'\xff\xd8\xffsynthetic').decode()
        self.server.private_takeovers.publish(job['id'], USER, image, 'challenge')
        journal = DeletionJournal(os.path.join(path, 'journal.sqlite'))
        deletion = AccountDeletion(self.server, journal, SimpleNamespace(delete=lambda _user: None))
        result = []

        def late_frame():
            result.append(self.post('/api/private-worker/takeover-frame',
                                    {'id': job['id'], 'lease': claimed['lease'], 'image': image, 'reason': 'challenge'},
                                    token=self.server.private_worker_token))

        with self.server.private_takeovers.lock:
            worker = threading.Thread(target=late_frame)
            worker.start()
            self.assertTrue(jobs.finish(job['id'], claimed['lease'], 'awaiting_email'))
            deletion.delete(USER)
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0][0], 409)
        self.assertIsNone(self.server.private_takeovers.view(job['id'], USER))

    def test_shared_requests_require_consent_ownership_and_confirmation(self):
        import optout
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_id = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        entry = {'id': entry_id, 'broker': 'Whitepages', 'listing_url': 'https://www.whitepages.com/name/Jane-Example/Somewhere'}
        @contextmanager
        def guard(user, checklist):
            yield user == USER and checklist == entry_id
        sent = []
        requests = SharedRequests(os.path.join(self.tempdir.name, f'shared-{time.time_ns()}.sqlite'), os.urandom(32))
        self.server.shared = SharedService(requests, [USER, OTHER_USER], guard, optout._build,
                                           lambda *args: sent.append(args))
        self.server.get_shared_entry = lambda _p, _k, token, _id: entry if token == 'valid' else None
        self.server.shared_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.shared_listing_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        body = {'checklist_id': entry_id, 'name': 'Jane Example', 'state': 'CA', 'verified': True, 'consent': True}
        self.assertEqual(self.post('/api/shared/prepare', body | {'consent': False})[0], 400)
        self.assertEqual(self.post('/api/shared/prepare', body, token='other')[0], 404)
        self.assertEqual(self.post('/api/shared/prepare', body | {'state': 'XX'})[0], 400)
        status, handoff = self.post('/api/shared/prepare', body | {'state': 'IL'})
        self.assertEqual(status, 200)
        self.assertEqual(handoff['routing']['route'], 'SUPPRESSION_FLOW')
        self.assertNotIn('draft', handoff)
        self.assertEqual(requests.list_for_user(USER), [])
        status, result = self.post('/api/shared/prepare', body)
        self.assertEqual(status, 200)
        self.assertEqual(result['routing']['route'], 'CA_DELETE_ACT')
        request_id = result['id']
        self.assertEqual(result['draft']['to'], 'privacyrequest@whitepages.com')
        self.assertIn('California Consumer Privacy Act', result['draft']['body'])
        self.assertIn('possible 45-day extension', result['draft']['body'])
        self.assertEqual(self.post('/api/shared/preview', {'id': request_id}, token='other')[0], 409)
        self.assertEqual(self.post('/api/shared/list', {}, token='other')[1]['requests'], [])
        self.assertEqual(self.post('/api/shared/send', {'id': request_id})[0], 400)
        self.assertEqual(sent, [])
        with patch('shared_service.privacy_routing.route', return_value={'route': 'CA_DELETE_ACT'}):
            self.assertEqual(self.post('/api/shared/send', {'id': request_id, 'confirm': True})[0], 409)
        old_draft = dict(requests.preview(USER, request_id))
        old_draft.pop('legal_routing')
        with patch.object(requests, 'preview', return_value=old_draft):
            self.assertEqual(self.post('/api/shared/send', {'id': request_id, 'confirm': True})[0], 409)
        self.assertEqual(sent, [])
        with patch.object(api, 'mark_checklist_submitted', return_value=True) as update_checklist:
            status, result = self.post('/api/shared/send', {'id': request_id, 'confirm': True})
        self.assertEqual(status, 200)
        self.assertTrue(result['checklist_updated'])
        update_checklist.assert_called_once_with('https://example.supabase.co', 'sb_publishable_test',
                                                 'valid', entry_id)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.post('/api/shared/send', {'id': request_id, 'confirm': True})[0], 409)
        self.assertEqual(len(sent), 1)

    def test_shared_send_is_disabled_without_monitor_and_test_allowlist(self):
        self.server.shared = SimpleNamespace(allowed_users={USER})
        self.assertEqual(self.post('/api/shared/prepare', {}, token='other')[0], 403)
        self.assertEqual(self.post('/api/shared/prepare', {})[0], 503)

    def test_non_california_legal_draft_keeps_reviewed_state_and_recipient(self):
        import optout
        import privacy_routing
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_id = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        entry = {'id': entry_id, 'broker': 'Whitepages',
                 'listing_url': 'https://www.whitepages.com/name/Jane-Example/Somewhere-CA'}
        @contextmanager
        def guard(user, checklist):
            yield user == USER and checklist == entry_id
        requests = SharedRequests(os.path.join(self.tempdir.name, f'shared-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        sent = []
        self.server.shared = SharedService(requests, [USER], guard, optout._build, lambda *args: sent.append(args))
        self.server.get_shared_entry = lambda *_: entry
        self.server.shared_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.shared_listing_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        body = {'checklist_id': entry_id, 'name': 'Jane Example', 'state': 'IA', 'verified': True, 'consent': True}
        route = privacy_routing.route
        with patch('shared_service.privacy_routing.route',
                   side_effect=lambda state, broker: route(state, broker, today=date(2026, 12, 5))):
            status, result = self.post('/api/shared/prepare', body)
            self.assertEqual(status, 200)
            draft = result['draft']
            self.assertEqual(draft['to'], 'support@whitepages.com')
            self.assertIn('resides in Iowa', draft['body'])
            self.assertIn('90 days', draft['body'])
            self.assertIn('the consumer provided', draft['body'])
            self.assertNotIn('resides in California', draft['body'])
            request_id = result['id']
            with patch('shared_service.privacy_routing.route', return_value={'route': 'APPLICABILITY_REVIEW'}):
                self.assertEqual(self.post('/api/shared/send', {'id': request_id, 'confirm': True})[0], 409)
            self.assertEqual(sent, [])
            with patch.object(api, 'mark_checklist_submitted', return_value=True):
                self.assertEqual(self.post('/api/shared/send', {'id': request_id, 'confirm': True})[0], 200)
            self.assertEqual(sent[0][0]['to'], 'support@whitepages.com')
            self.assertEqual(sent[0][0]['body'], draft['body'])

    def test_spokeo_assistance_is_reviewed_and_allowlisted(self):
        import optout
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_id = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        entry = {'id': entry_id, 'broker': 'Spokeo',
                 'listing_url': 'https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678'}
        @contextmanager
        def guard(user, checklist):
            yield user == USER and checklist == entry_id
        sent = []
        requests = SharedRequests(os.path.join(self.tempdir.name, f'spokeo-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        self.server.shared = SharedService(requests, [USER], guard, optout._build, lambda *args: sent.append(args))
        self.server.get_shared_entry = lambda _p, _k, _token, _id: entry
        self.server.shared_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.shared_listing_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        body = {'checklist_id': entry_id, 'name': 'Jane Example', 'state': 'CO', 'verified': True, 'consent': True}
        self.assertEqual(self.post('/api/shared/prepare', body, token='other')[0], 403)
        self.assertEqual(self.post('/api/shared/prepare', body | {'verified': False})[0], 400)
        status, result = self.post('/api/shared/prepare', body)
        self.assertEqual(status, 200)
        self.assertEqual(result['draft']['to'], 'privacy@spokeo.com')
        self.assertEqual(self.post('/api/shared/send', {'id': result['id']})[0], 400)
        self.assertEqual(sent, [])
        with patch.object(api, 'mark_checklist_submitted', side_effect=api.AuthUnavailable('offline')):
            status, sent_result = self.post('/api/shared/send', {'id': result['id'], 'confirm': True})
        self.assertEqual(status, 200)
        self.assertFalse(sent_result['checklist_updated'])
        self.assertIn('set its status to Submitted manually', sent_result['message'])
        self.assertEqual(len(sent), 1)

    def test_shared_reply_view_is_review_state_and_owner_scoped(self):
        import optout
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_id = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        entry = {'id': entry_id, 'broker': 'Whitepages',
                 'listing_url': 'https://www.whitepages.com/name/Jane-Example/Somewhere'}
        @contextmanager
        def guard(user, checklist):
            yield user == USER and checklist == entry_id
        def fetch_replies(message_id, *, related_ids=()):
            self.assertEqual(related_ids, ())
            raw = (f'From: Whitepages <privacy@example.test>\r\n'
                   f'Subject: Re: Request\r\nIn-Reply-To: {message_id}\r\n'
                   'Content-Type: text/plain; charset=utf-8\r\n\r\n'
                   'Please review this response.\r\n')
            return [raw.encode()]
        requests = SharedRequests(os.path.join(self.tempdir.name, f'shared-reply-{time.time_ns()}.sqlite'),
                                  os.urandom(32))
        self.addCleanup(requests.close)
        self.server.shared = SharedService(requests, [USER, OTHER_USER], guard, optout._build,
                                           lambda *_: None, fetch_replies=fetch_replies)
        self.server.get_shared_entry = lambda _p, _k, _token, _id: entry
        self.server.shared_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.shared_listing_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        status, result = self.post('/api/shared/prepare', {
            'checklist_id': entry_id, 'name': 'Jane Example', 'state': 'CA', 'verified': True, 'consent': True,
        })
        self.assertEqual(status, 200)
        request_id = result['id']
        self.assertEqual(self.post('/api/shared/reply', {'id': request_id})[0], 409)
        self.assertEqual(self.post('/api/shared/reply', {'id': request_id}, token='other')[0], 409)
        self.assertTrue(requests._transition(request_id, 'prepared', 'review'))
        status, result = self.post('/api/shared/reply', {'id': request_id})
        self.assertEqual(status, 200)
        self.assertEqual(result['replies'][0]['body'], 'Please review this response.')
        self.assertEqual(self.post('/api/shared/reply', {'id': request_id, 'other': True})[0], 400)

    def test_confirmed_state_rejection_is_owner_and_state_scoped(self):
        import optout
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_ids = ['21713c8a-4840-4ee9-8c12-54829b9c9ad0', '21713c8a-4840-4ee9-8c12-54829b9c9ad1',
                     '21713c8a-4840-4ee9-8c12-54829b9c9ad2']
        @contextmanager
        def guard(user, checklist):
            yield user in (USER, OTHER_USER) and checklist in entry_ids
        def fetch_replies(message_id, *, related_ids=()):
            return [(f'From: broker@example.test\r\nIn-Reply-To: {message_id}\r\n'
                     'Content-Type: text/plain\r\n\r\nWe do not process requests from your state.').encode()]
        requests = SharedRequests(os.path.join(self.tempdir.name, f'rejection-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        sent = []
        self.server.shared = SharedService(requests, [USER, OTHER_USER], guard, optout._build,
                                           lambda *args: sent.append(args), fetch_replies=fetch_replies)
        self.server.get_shared_entry = lambda _p, _k, _token, entry_id: {
            'id': entry_id, 'broker': 'Whitepages', 'listing_url': 'https://www.whitepages.com/name/Jane-Example/Somewhere'}
        self.server.shared_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.shared_listing_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        body = {'checklist_id': entry_ids[0], 'name': 'Jane Example', 'state': 'CA', 'verified': True, 'consent': True}
        request_id = self.post('/api/shared/prepare', body)[1]['id']
        pending_id = self.post('/api/shared/prepare', body | {'checklist_id': entry_ids[1]})[1]['id']
        self.assertEqual(self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': True})[0], 409)
        self.assertTrue(requests._transition(request_id, 'prepared', 'review'))
        self.assertEqual(self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': False})[0], 400)
        self.assertEqual(self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': True}, token='other')[0], 409)
        with patch.object(self.server.shared, 'fetch_replies', return_value=[]):
            self.assertEqual(self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': True})[0], 409)
        self.assertEqual(self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': True, 'state': 'CO'})[0], 409)
        status, result = self.post('/api/shared/state-rejection', {'id': request_id, 'confirm': True})
        self.assertEqual(status, 200)
        self.assertEqual(result['routing']['route'], 'SUPPRESSION_FLOW')
        self.assertEqual(self.post('/api/shared/send', {'id': pending_id, 'confirm': True})[0], 409)
        self.assertEqual(sent, [])
        status, result = self.post('/api/shared/prepare', body | {'checklist_id': entry_ids[2]})
        self.assertEqual(status, 200)
        self.assertEqual(result['routing']['route'], 'SUPPRESSION_FLOW')
        self.assertNotIn('draft', result)
        self.assertFalse(requests.has_state_rejection(USER, 'whitepages', 'CO'))
        self.assertFalse(requests.has_state_rejection(OTHER_USER, 'whitepages', 'CA'))
        self.assertFalse(requests.has_state_rejection(USER, 'spokeo', 'CA'))
        self.assertNotIn(b'California', requests._row(USER, request_id)['draft'])

    def test_legacy_rejection_requires_explicit_original_residence(self):
        import optout
        from shared_requests import SharedRequests
        from shared_service import SharedService
        entry_id = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        @contextmanager
        def guard(user, checklist):
            yield user == USER and checklist == entry_id
        def fetch_replies(message_id, *, related_ids=()):
            return [(f'From: broker@example.test\r\nIn-Reply-To: {message_id}\r\n\r\n'
                     'We cannot process requests from your state.').encode()]
        requests = SharedRequests(os.path.join(self.tempdir.name, f'legacy-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        self.server.shared = SharedService(requests, [USER, OTHER_USER], guard, optout._build,
                                           lambda *_: None, fetch_replies=fetch_replies)
        draft = optout.make_draft({'broker': 'whitepages', 'name': 'Jane Example',
                                   'listing': 'https://www.whitepages.com/name/Jane-Example/Somewhere',
                                   'verified': True, 'authorized': True})
        request_id = requests.prepare(USER, entry_id, 'whitepages', draft, consent=True)
        self.assertTrue(requests._transition(request_id, 'prepared', 'review'))
        data = {'id': request_id, 'confirm': True}
        self.assertEqual(self.post('/api/shared/state-rejection', data)[0], 409)
        self.assertEqual(self.post('/api/shared/state-rejection', data | {'state': 'XX'})[0], 400)
        self.assertEqual(self.post('/api/shared/state-rejection', data | {'state': 'CA'}, token='other')[0], 409)
        self.assertFalse(requests.has_state_rejection(USER, 'whitepages', 'CA'))
        self.assertEqual(self.post('/api/shared/state-rejection', data | {'state': 'CA'})[0], 200)
        self.assertTrue(requests.has_state_rejection(USER, 'whitepages', 'CA'))
        self.assertFalse(requests.has_state_rejection(USER, 'whitepages', 'CO'))

    def test_features_are_authenticated_and_scoped_to_each_allowlist(self):
        self.server.shared = SimpleNamespace(allowed_users={USER})
        self.server.mail = SimpleNamespace(allowed_users={OTHER_USER})
        self.assertEqual(self.post('/api/features', {}, token=None)[0], 401)
        self.assertEqual(self.post('/api/features', {})[1],
                         {'account_deletion': False, 'shared_mailbox': True, 'connected_mail': False, 'browser_queue': False, 'private_browser': False, 'private_takeover': False, 'weekly_search': False, 'breach_monitoring': False})
        self.assertEqual(self.post('/api/features', {}, token='other')[1],
                         {'account_deletion': False, 'shared_mailbox': False, 'connected_mail': True, 'browser_queue': False, 'private_browser': False, 'private_takeover': False, 'weekly_search': False, 'breach_monitoring': False})
        self.server.shared = None
        self.server.mail = None
        self.assertEqual(self.post('/api/features', {})[1],
                         {'account_deletion': False, 'shared_mailbox': False, 'connected_mail': False, 'browser_queue': False, 'private_browser': False, 'private_takeover': False, 'weekly_search': False, 'breach_monitoring': False})

    def test_private_browser_review_and_worker_are_scoped(self):
        from private_browser_jobs import PrivateBrowserJobs
        self.server.private_browser_jobs = PrivateBrowserJobs(
            os.path.join(self.tempdir.name, f'private-browser-{time.time_ns()}.sqlite'), b'k' * 32)
        self.server.private_worker_token = 'p' * 48
        self.server.private_browser_users = frozenset({USER, OTHER_USER})
        worker = {'Authorization': 'Bearer ' + self.server.private_worker_token}
        details = {'listing': 'https://www.spokeo.com/Example/City/CA/p12345678',
                   'email': 'person@example.test', 'verified': True, 'authorized': True}
        self.assertEqual(self.post('/api/private-browser/create', details | {'authorized': False})[0], 400)
        status, created = self.post('/api/private-browser/create', details)
        self.assertEqual(status, 201)
        self.assertEqual(self.post('/api/private-browser/list', {}, token='other')[1]['jobs'], [])
        listed = self.post('/api/private-browser/list', {})[1]['jobs']
        self.assertEqual([job['id'] for job in listed], [created['id']])
        self.assertNotIn('email', listed[0])
        self.assertEqual(self.post('/api/private-worker/claim', {}, extra_headers=worker)[1]['job'], None)
        self.assertEqual(self.post('/api/private-browser/preview', {'id': created['id']}, token='other')[0], 404)
        self.assertEqual(self.post('/api/private-browser/preview', {'id': created['id']})[1]['email'],
                         details['email'])
        review = {'id': created['id'], 'revision': created['revision'], 'approve': True}
        self.assertEqual(self.post('/api/private-browser/review', review, token='other')[0], 409)
        self.assertEqual(self.post('/api/private-browser/review', review)[0], 200)
        self.assertEqual(self.post('/api/private-worker/claim', {}, extra_headers={'Authorization': 'Bearer wrong'})[0], 401)
        claimed = self.post('/api/private-worker/claim', {}, extra_headers=worker)[1]['job']
        self.assertEqual(claimed['listing'], details['listing'])
        self.assertEqual(self.post('/api/private-worker/finish',
                                   {'id': claimed['id'], 'lease': '0' * 64, 'outcome': 'awaiting_email'},
                                   extra_headers=worker)[0], 409)
        self.assertEqual(self.post('/api/private-worker/finish',
                                   {'id': claimed['id'], 'lease': claimed['lease'], 'outcome': 'awaiting_email'},
                                   extra_headers=worker)[0], 200)
        self.assertEqual(self.post('/api/private-browser/status', {'id': created['id']})[1]['state'],
                         'awaiting_email')

    def test_private_browser_tampering_returns_storage_error(self):
        from private_browser_jobs import PrivateBrowserJobs
        path = os.path.join(self.tempdir.name, f'tampered-{time.time_ns()}.sqlite')
        self.server.private_browser_jobs = PrivateBrowserJobs(path, b'k' * 32)
        self.server.private_worker_token = 'p' * 48
        self.server.private_browser_users = frozenset({USER})
        details = {'listing': 'https://www.spokeo.com/Example/City/CA/p12345678',
                   'email': 'person@example.test', 'verified': True, 'authorized': True}
        created = self.post('/api/private-browser/create', details)[1]
        with sqlite3.connect(path) as db:
            db.execute("UPDATE private_browser_jobs SET revision = 'tampered'")
        self.assertEqual(self.post('/api/private-browser/preview', {'id': created['id']})[0], 503)

    def test_takeover_requires_owner_and_current_worker_lease(self):
        from private_browser_jobs import PrivateBrowserJobs
        self.server.private_browser_jobs = PrivateBrowserJobs(
            os.path.join(self.tempdir.name, f'takeover-{time.time_ns()}.sqlite'), b'k' * 32)
        self.server.private_worker_token = 'p' * 48
        self.server.private_browser_users = frozenset({USER, OTHER_USER})
        jobs = self.server.private_browser_jobs
        job = jobs.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        self.assertTrue(jobs.review(USER, job['id'], job['revision'], True))
        claimed = jobs.claim()
        worker = {'Authorization': 'Bearer ' + self.server.private_worker_token}
        frame = {'id': job['id'], 'lease': claimed['lease'], 'reason': 'challenge',
                 'image': base64.b64encode(b'\xff\xd8\xffsynthetic').decode()}
        self.assertEqual(self.post('/api/private-worker/takeover-frame', frame, extra_headers=worker)[0], 404)
        self.server.private_takeovers = api.Takeovers()
        self.assertEqual(self.post('/api/private-worker/takeover-frame',
                                   frame | {'lease': '0' * 64}, extra_headers=worker)[0], 409)
        self.assertEqual(self.post('/api/private-worker/takeover-frame', frame,
                                   extra_headers={'Authorization': 'Bearer wrong'})[0], 401)
        status, published = self.post('/api/private-worker/takeover-frame', frame, extra_headers=worker)
        self.assertEqual(status, 200)
        self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']}, token='other')[0], 404)
        status, viewed = self.post('/api/private-browser/takeover', {'id': job['id']})
        self.assertEqual(status, 200)
        self.assertEqual(viewed['image'], frame['image'])
        action = {'id': job['id'], 'session': published['session'],
                  'sequence': published['sequence'], 'action': {'type': 'cancel'}}
        self.assertEqual(self.post('/api/private-browser/takeover', action, token='other')[0], 404)
        self.assertEqual(self.post('/api/private-browser/takeover',
                                   action | {'action': {'type': 'click', 'x': 1024, 'y': 0}})[0], 400)
        self.assertEqual(self.post('/api/private-browser/takeover', action)[0], 200)
        wait = {'id': job['id'], 'lease': claimed['lease'], 'session': published['session'],
                'sequence': published['sequence']}
        self.assertEqual(self.post('/api/private-worker/takeover-wait', wait, extra_headers=worker)[1]['action'],
                         {'type': 'cancel'})
        self.assertEqual(self.post('/api/private-browser/takeover', action)[0], 409)
        self.assertEqual(self.post('/api/private-worker/finish',
                                   {'id': job['id'], 'lease': claimed['lease'], 'outcome': 'failed'},
                                   extra_headers=worker)[0], 200)
        self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']})[0], 404)

    def test_takeover_long_poll_unblocks_when_owner_acts(self):
        from private_browser_jobs import PrivateBrowserJobs
        self.server.private_browser_jobs = PrivateBrowserJobs(
            os.path.join(self.tempdir.name, f'takeover-wait-{time.time_ns()}.sqlite'), b'k' * 32)
        self.server.private_worker_token = 'p' * 48
        self.server.private_browser_users = frozenset({USER})
        self.server.private_takeovers = api.Takeovers()
        jobs = self.server.private_browser_jobs
        job = jobs.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        jobs.review(USER, job['id'], job['revision'], True)
        claimed = jobs.claim()
        worker = {'Authorization': 'Bearer ' + self.server.private_worker_token}
        status, frame = self.post('/api/private-worker/takeover-frame', {
            'id': job['id'], 'lease': claimed['lease'], 'reason': 'challenge',
            'image': base64.b64encode(b'\xff\xd8\xffsynthetic').decode(),
        }, extra_headers=worker)
        self.assertEqual(status, 200)
        responses = []
        wait = {'id': job['id'], 'lease': claimed['lease'],
                'session': frame['session'], 'sequence': frame['sequence']}
        thread = threading.Thread(target=lambda: responses.append(
            self.post('/api/private-worker/takeover-wait', wait, extra_headers=worker)))
        thread.start()
        try:
            action = {'id': job['id'], 'session': frame['session'], 'sequence': frame['sequence'],
                      'action': {'type': 'click', 'x': 20, 'y': 30}}
            self.assertEqual(self.post('/api/private-browser/takeover', action)[0], 200)
        finally:
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(responses, [(200, {'action': {'type': 'click', 'x': 20, 'y': 30}})])

    def test_matching_profile_is_private_and_requires_consent_and_account_guard(self):
        from shared_requests import SharedRequests
        from shared_service import SharedService
        @contextmanager
        def account(user):
            yield user != OTHER_USER
        requests = SharedRequests(os.path.join(self.tempdir.name, f'profiles-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        self.server.shared = SharedService(requests, [USER, OTHER_USER], lambda *_: None,
                                           lambda *_: None, lambda *_: None, account_guard=account)
        profile = {'names': ['Example Person'], 'locations': ['Example City'], 'addresses': ['123 Private Street']}
        self.assertEqual(self.post('/api/shared/profile/save', {'profile': profile})[0], 400)
        self.assertEqual(self.post('/api/shared/profile/save', {'profile': profile, 'consent': True}, token='other')[0], 409)
        self.assertEqual(self.post('/api/shared/profile/save', {'profile': profile, 'consent': True})[0], 200)
        self.assertEqual(self.post('/api/shared/profile/get', {})[1]['profile'], profile)
        self.assertIsNone(self.post('/api/shared/profile/get', {}, token='other')[1]['profile'])
        self.assertEqual(self.post('/api/shared/profile/delete', {}, token='other')[0], 200)
        self.assertEqual(self.post('/api/shared/profile/get', {})[1]['profile'], profile)
        self.assertEqual(self.post('/api/shared/profile/delete', {})[0], 200)
        self.assertIsNone(self.post('/api/shared/profile/get', {})[1]['profile'])
        self.assertEqual(self.post('/api/shared/profile/get', {}, token=None)[0], 401)

    def test_weekly_search_is_allowlisted_separately_consented_and_deleted_with_profile(self):
        from shared_requests import SharedRequests
        from shared_service import SharedService
        from weekly_search import WeeklySearch

        @contextmanager
        def account(_user):
            yield True

        requests = SharedRequests(os.path.join(self.tempdir.name, f'weekly-{time.time_ns()}.sqlite'), os.urandom(32))
        self.addCleanup(requests.close)
        self.server.shared = SharedService(requests, [USER, OTHER_USER], lambda *_: None,
                                           lambda *_: None, lambda *_: None, account_guard=account)
        self.server.weekly_search = WeeklySearch(requests, [USER], account, lambda *_: [])
        self.server.weekly_monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        profile = {'names': ['Example Person'], 'locations': [], 'addresses': [], 'birthday': '', 'phone': ''}
        self.assertTrue(self.post('/api/features', {})[1]['weekly_search'])
        self.assertFalse(self.post('/api/features', {}, token='other')[1]['weekly_search'])
        self.assertEqual(self.post('/api/shared/weekly/enable', {'consent': True, 'profile': profile}, token='other')[0], 503)
        self.assertEqual(self.post('/api/shared/profile/save', {'profile': profile, 'consent': True})[0], 200)
        self.assertEqual(self.post('/api/shared/weekly/enable', {'consent': False, 'profile': profile})[0], 400)
        self.assertEqual(self.post('/api/shared/weekly/enable', {'consent': True, 'profile': profile})[0], 200)
        self.assertTrue(self.post('/api/shared/weekly/get', {})[1]['enabled'])
        self.assertEqual(self.post('/api/shared/profile/delete', {})[0], 200)
        self.assertFalse(self.post('/api/shared/weekly/get', {})[1]['enabled'])
        self.assertEqual(self.post('/api/shared/weekly/get', {}, token=None)[0], 401)

    def test_requires_auth_and_restricts_private_mailbox(self):
        for path in ('/api/search', '/api/email', '/api/ask'):
            self.assertEqual(self.post(path, {}, token=None)[0], 401)
            self.assertEqual(self.post(path, {}, token='invalid')[0], 401)
            self.assertEqual(self.post(path, {}, origin='https://evil.example')[0], 403)
        for path in ('/api/inbox', '/api/history', '/api/optout/send'):
            self.assertEqual(self.post(path, {})[0], 404)

    def test_browser_queue_is_user_scoped_and_submission_requires_review(self):
        self.server.browser_jobs = api.BrowserJobs(os.path.join(self.tempdir.name, f'browser-{time.time_ns()}.sqlite'))
        self.server.worker_token = 'w' * 48
        self.server.browser_users = frozenset({USER})
        self.assertTrue(self.post('/api/features', {})[1]['browser_queue'])
        self.assertEqual(self.post('/api/browser-jobs/create', {'listing_url': 'https://broker.example'})[0], 400)
        self.assertEqual(self.post('/api/browser-jobs/create', {}, token='other')[0], 403)
        self.assertFalse(self.post('/api/features', {}, token='other')[1]['browser_queue'])
        status, created = self.post('/api/browser-jobs/create', {})
        self.assertEqual((status, created['state']), (202, 'queued'))
        job_id = created['id']
        self.assertEqual(self.post('/api/browser-jobs/list', {}, token='other')[0], 403)
        self.assertEqual(self.post('/api/worker/claim', {}, extra_headers={'Authorization': 'Bearer wrong'})[0], 401)
        status, claimed = self.post('/api/worker/claim', {}, origin='https://untrusted.example',
                                    extra_headers={'Authorization': 'Bearer ' + self.server.worker_token})
        self.assertEqual(status, 200)
        self.assertEqual(claimed['job'], {'id': job_id})
        self.assertEqual(self.post('/api/browser-jobs/dismiss', {'id': job_id})[0], 409)
        self.assertEqual(self.post('/api/worker/await-review', {'id': job_id},
                                   extra_headers={'Authorization': 'Bearer ' + self.server.worker_token})[0], 200)
        self.assertEqual(self.post('/api/browser-jobs/review', {'id': job_id, 'approve': True}, token='other')[0], 403)
        self.assertEqual(self.post('/api/worker/decision', {'id': job_id},
                                   extra_headers={'Authorization': 'Bearer ' + self.server.worker_token})[1],
                         {'decision': 'pending'})
        self.assertEqual(self.post('/api/browser-jobs/review', {'id': job_id, 'approve': True})[0], 200)
        self.assertEqual(self.post('/api/worker/decision', {'id': job_id},
                                   extra_headers={'Authorization': 'Bearer ' + self.server.worker_token})[1],
                         {'decision': 'approved'})
        self.assertEqual(self.post('/api/worker/finish', {'id': job_id, 'success': True},
                                   extra_headers={'Authorization': 'Bearer ' + self.server.worker_token})[0], 200)
        job = self.post('/api/browser-jobs/list', {})[1]['jobs'][0]
        self.assertEqual((job['state'], job['outcome']), ('completed', 'mock_request_received'))
        self.assertNotIn('listing_url', job)
        self.assertEqual(self.post('/api/browser-jobs/dismiss', {'id': job_id}, token='other')[0], 403)
        self.assertEqual(self.post('/api/browser-jobs/dismiss', {'id': job_id})[0], 200)
        self.assertEqual(self.post('/api/browser-jobs/list', {})[1]['jobs'], [])

    def test_authenticated_ai_and_tavily_consent(self):
        with patch.object(api.preview.local_ai, 'ask', return_value='Advice'):
            status, data = self.post('/api/ask', {'question': 'Help'})
            self.assertEqual(status, 202)
            for _ in range(100):
                status, result = self.post('/api/job', {'id': data['job']})
                if status != 202: break
                time.sleep(.01)
            self.assertEqual((status, result['answer']), (200, 'Advice'))
        self.assertEqual(self.post('/api/search', {'provider': 'tavily'})[0], 400)
        self.assertEqual(self.post('/api/search', {'provider': 'searxng', 'consent': True})[0], 400)
        self.assertEqual(self.post('/api/ask', {'question': 'Help', 'dashboard': True})[0], 400)
        candidate = {'title': 'Jane Example', 'url': 'https://spokeo.com/person', 'snippet': 'Possible listing'}
        results = api.pipbot.SearchResults([candidate], None, 1)
        with patch.object(api.pipbot, 'search_tavily', return_value=results) as search:
            status, data = self.post('/api/search', {'provider': 'tavily', 'consent': True,
                                                     'name': 'Jane Example', 'place': '', 'broker': 'spokeo'})
            self.assertEqual(status, 200); self.assertEqual(data['results'][0]['title'], 'Jane Example')
            self.assertEqual(search.call_args.args[2], 'test')

    def test_new_brokers_search_with_consent_and_official_optout(self):
        for broker_id in ('truepeoplesearch', 'fastpeoplesearch', 'peoplefinders'):
            broker = api.pipbot.BROKERS[broker_id]
            body = {'provider': 'tavily', 'name': 'Jane Example', 'place': 'Chicago',
                    'broker': broker_id, 'consent': True, 'review': True}
            with self.subTest(broker=broker_id), patch.object(
                api.pipbot, 'search_tavily', return_value=api.pipbot.SearchResults([], None, 0)
            ) as search:
                status, result = self.post('/api/search', body)
                self.assertEqual(status, 200)
                self.assertEqual(result['optout'], broker.optout)
                self.assertEqual(search.call_args.args[:2],
                                 (f'site:{broker.domain} Jane Example Chicago', broker))
                self.assertEqual(self.post('/api/search', {**body, 'consent': False})[0], 400)
                self.assertEqual(search.call_count, 1)

    def test_public_web_search_requires_consent_for_sensitive_fields(self):
        body = {'provider': 'tavily', 'name': 'Jane Example', 'place': 'Chicago IL',
                'broker': 'web', 'consent': True, 'review': True, 'phone': '555-0100'}
        with patch.object(api.pipbot, 'search_tavily', return_value=api.pipbot.SearchResults([], None, 0)) as search:
            self.assertEqual(self.post('/api/search', body)[0], 400)
            search.assert_not_called()
            status, result = self.post('/api/search', body | {'sensitive_consent': True})
            self.assertEqual(status, 200)
            self.assertIsNone(result['optout'])
            self.assertEqual(search.call_args.args[:2], ('Jane Example Chicago IL 555-0100', None))

    def test_broker_list_uses_predefined_domains_and_requires_consent(self):
        body = {'provider': 'tavily', 'name': 'Jane Example', 'place': 'Chicago IL',
                'broker': 'brokers', 'consent': True, 'review': True}
        with patch.object(api.pipbot, 'search_tavily', return_value=api.pipbot.SearchResults([], None, 0)) as search:
            self.assertEqual(self.post('/api/search', body | {'consent': False})[0], 400)
            search.assert_not_called()
            status, result = self.post('/api/search', body)
            self.assertEqual(status, 200)
            self.assertIsNone(result['optout'])
            self.assertEqual(search.call_args.kwargs['domains'], api.pipbot.BROKER_SEARCH_DOMAINS)
            self.assertEqual(search.call_args.args[:2], ('Jane Example Chicago IL', None))

    def test_grouped_broker_search_covers_list(self):
        body = {'provider': 'tavily', 'name': 'Jane Example', 'place': 'Chicago IL',
                'broker': 'brokers', 'consent': True, 'review': True}
        groups = []
        def fake_search(query, broker, key, *, domains):
            groups.append(domains)
            return api.pipbot.SearchResults([
                {'title': 'Possible listing', 'url': f'https://{domains[0]}/person/{i}', 'snippet': ''}
                for i in range(20)
            ], None, 20)
        with patch.object(api.pipbot, 'search_tavily', side_effect=fake_search) as search:
            results = []
            for group in range(6):
                status, result = self.post('/api/search', body | {'broker_group': group})
                self.assertEqual(status, 200)
                self.assertEqual(result['broker_group'], group)
                results.extend(result['results'])
            self.assertEqual(len(results), 120)
            self.assertEqual(tuple(domain for group in groups for domain in group),
                             api.pipbot.BROKER_SEARCH_DOMAINS)
            self.assertEqual(search.call_count, 6)

    def test_grouped_broker_search_requires_consent_and_valid_group(self):
        body = {'provider': 'tavily', 'name': 'Jane Example', 'place': 'Chicago IL',
                'broker': 'brokers', 'consent': True, 'review': True}
        with patch.object(api.pipbot, 'search_tavily') as search:
            self.assertEqual(self.post('/api/search', body | {'consent': False, 'broker_group': 0})[0], 400)
            for group in (True, -1, 6, '0'):
                self.assertEqual(self.post('/api/search', body | {'broker_group': group})[0], 400)
            self.assertEqual(self.post('/api/search', body | {'broker': 'web', 'broker_group': 0})[0], 400)
            search.assert_not_called()

    def test_breach_endpoints_require_allowlist_and_healthy_worker(self):
        self.assertEqual(self.post('/api/breach/list', {})[0], 503)
        monitor = SimpleNamespace(allowed_users={USER}, status=lambda user: [])
        self.server.breach_monitor = monitor
        self.assertEqual(self.post('/api/breach/list', {}, token='other')[0], 403)
        self.assertEqual(self.post('/api/breach/list', {}, token=None)[0], 401)
        self.assertEqual(self.post('/api/breach/start', {'email': 'one@example.test', 'consent': True})[0], 503)
        self.server.breach_worker = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        calls = []
        monitor.start = lambda user, email, consent: calls.append((user, email, consent)) or 'id'
        self.assertEqual(self.post('/api/breach/start', {'email': 'one@example.test', 'consent': True})[0], 200)
        self.assertEqual(calls, [(USER, 'one@example.test', True)])
        self.assertEqual(self.post('/api/breach/list', {})[1]['worker_available'], True)

    def test_job_is_private_and_polling_does_not_consume_quota(self):
        started = threading.Event()
        release = threading.Event()
        def wait_for_release(*args):
            started.set()
            release.wait(5)
            return 'Private advice'
        with patch.object(api.preview.local_ai, 'ask', side_effect=wait_for_release):
            status, result = self.post('/api/ask', {'question': 'Help'})
            self.assertEqual(status, 202)
            job = result['job']
            self.assertTrue(started.wait(2))
            try:
                self.assertEqual(self.post('/api/job', {'id': job}, token='other')[0], 404)
                self.assertEqual(self.post('/api/job', {'id': job}, token=None)[0], 401)
                for _ in range(15):
                    self.assertEqual(self.post('/api/job', {'id': job})[0], 202)
            finally:
                release.set()
            for _ in range(100):
                status, result = self.post('/api/job', {'id': job})
                if status == 200: break
                time.sleep(.01)
            self.assertEqual(result['answer'], 'Private advice')
            self.assertEqual(self.post('/api/job', {'id': job})[1]['answer'], 'Private advice')
            self.server.jobs.expire(job)
            self.assertEqual(self.post('/api/job', {'id': job})[0], 404)
        with closing(sqlite3.connect(self.server.quota.path)) as db:
            self.assertEqual(db.execute('SELECT SUM(count) FROM usage').fetchone()[0], 1)

    def test_account_cleanup_waits_for_ai_worker_and_only_removes_own_results(self):
        started = threading.Event()
        release = threading.Event()

        def wait_for_release(*args):
            started.set()
            release.wait(5)
            return 'Private advice'

        with patch.object(api.preview.local_ai, 'ask', side_effect=wait_for_release):
            status, result = self.post('/api/ask', {'question': 'Help'})
            self.assertEqual(status, 202)
            job_id = result['job']
            self.assertTrue(started.wait(2))
            try:
                self.assertFalse(self.server.jobs.delete_for_user(USER))
                self.assertEqual(self.server.jobs.get(USER, job_id)['state'], 'pending')
            finally:
                release.set()
            for _ in range(100):
                job = self.server.jobs.get(USER, job_id)
                if job and job['state'] == 'done':
                    break
                time.sleep(.01)
            self.assertEqual(job['state'], 'done')
            with self.server.jobs.lock:
                self.server.jobs.jobs['other-job'] = {'user': OTHER_USER, 'state': 'done'}
            try:
                self.assertTrue(self.server.jobs.delete_for_user(USER))
                self.assertIsNone(self.server.jobs.get(USER, job_id))
                self.assertIsNotNone(self.server.jobs.get(OTHER_USER, 'other-job'))
            finally:
                self.server.jobs.expire('other-job')

    def test_rate_limit(self):
        for _ in range(10):
            self.assertNotEqual(self.post('/api/email', {'message': 'Hello'})[0], 429)
        status, response = self.post('/api/email', {'message': 'Hello'})
        self.assertEqual(status, 429)
        self.assertEqual(response['retry_after_seconds'], 61)

    def test_takeover_has_a_separate_bounded_rate_limit_for_allowlisted_users(self):
        from private_browser_jobs import PrivateBrowserJobs
        self.server.private_browser_jobs = PrivateBrowserJobs(
            os.path.join(self.tempdir.name, f'takeover-rate-{time.time_ns()}.sqlite'), b'k' * 32)
        self.server.private_browser_users = frozenset({USER})
        self.server.private_takeovers = api.Takeovers()
        jobs = self.server.private_browser_jobs
        job = jobs.create(USER, 'https://www.spokeo.com/Example/City/CA/p12345678', 'person@example.test')
        jobs.review(USER, job['id'], job['revision'], True)
        jobs.claim()
        self.server.private_takeovers.publish(
            job['id'], USER, base64.b64encode(b'\xff\xd8\xffsynthetic').decode(), 'challenge')
        for _ in range(10):
            self.assertNotEqual(self.post('/api/email', {'message': 'Hello'})[0], 429)
        self.assertEqual(self.post('/api/email', {'message': 'Hello'})[0], 429)
        for _ in range(60):
            self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']})[0], 200)
        self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']})[0], 429)
        for _ in range(10):
            self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']}, token='other')[0], 403)
        self.assertEqual(self.post('/api/private-browser/takeover', {'id': job['id']}, token='other')[0], 429)

    def test_ai_capacity_rejects_without_consuming_daily_quota(self):
        api.AI_SLOT.acquire()
        try:
            self.assertEqual(self.post('/api/ask', {'question': 'Help'})[0], 429)
            self.assertEqual(self.post('/api/email', {'message': 'Hello', 'ai': True})[0], 429)
            self.assertEqual(self.post('/api/email', {'message': 'Hello'})[0], 200)
        finally:
            api.AI_SLOT.release()
        with closing(sqlite3.connect(self.server.quota.path)) as db:
            self.assertEqual(db.execute('SELECT SUM(count) FROM usage').fetchone()[0], 1)

    def test_mail_connection_is_opt_in_user_scoped_and_disconnectable(self):
        class FakeProvider:
            provider = 'google'
            def authorization_url(self, state, challenge):
                return 'https://accounts.example/authorize'
            def exchange(self, code, verifier):
                self.assert_code = code
                return {'refresh_token': 'private-token', 'address': 'user@example.test'}
            def refresh(self, token):
                return 'access-token', 'rotated-token'
            def revoke(self, token):
                return True
            def _json(self, request):
                return {'messages': []}
        vault = MailVault(os.path.join(self.tempdir.name, 'mail-' + str(time.time_ns()) + '.sqlite'), os.urandom(32))
        self.server.mail = MailConnections(vault, {'google': FakeProvider()}, [USER, OTHER_USER])
        self.assertEqual(self.post('/api/mail/start', {'provider': 'google'})[0], 400)
        status, started = self.post('/api/mail/start', {'provider': 'google', 'consent': True})
        self.assertEqual(status, 200)
        state = started['state']
        self.assertEqual(self.post('/api/mail/finish', {'provider': 'google', 'state': state, 'code': 'code'}, token='other')[0], 400)
        self.assertEqual(self.post('/api/mail/finish', {'provider': 'google', 'state': state, 'code': 'code'})[0], 200)
        self.assertEqual(self.post('/api/mail/finish', {'provider': 'google', 'state': state, 'code': 'code'})[0], 400)
        self.assertEqual(self.post('/api/mail/list', {}, token='other')[1]['mailboxes'], [])
        boxes = self.post('/api/mail/list', {})[1]['mailboxes']
        self.assertEqual(boxes[0]['address'], 'user@example.test')
        self.assertNotIn('private-token', json.dumps(boxes))
        self.assertEqual(self.post('/api/mail/recent', {'mailbox_id': boxes[0]['id']}, token='other')[0], 400)
        self.assertEqual(self.post('/api/mail/recent', {'mailbox_id': boxes[0]['id']})[1]['messages'], [])
        self.assertEqual(vault.get(USER, boxes[0]['id'])['credentials']['refresh_token'], 'rotated-token')
        self.assertEqual(self.post('/api/mail/disconnect', {'provider': 'google'}, token='other')[0], 200)
        self.assertEqual(len(self.post('/api/mail/list', {})[1]['mailboxes']), 1)
        self.assertEqual(self.post('/api/mail/disconnect', {'provider': 'google'}), (200, {'revoked': True}))
        self.assertEqual(self.post('/api/mail/list', {})[1]['mailboxes'], [])

    def test_mail_callback_redirects_to_fragment_and_never_renders_code(self):
        self.server.mail = MailConnections(None, {'google': object()}, [USER])
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/api/mail/oauth/google/callback?state=' + 'a' * 43 + '&code=authorization-code')
        response = conn.getresponse()
        self.assertEqual(response.status, 303)
        location = response.getheader('Location')
        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
        self.assertEqual(response.read(), b'')
        fragment = urlsplit(location).fragment
        self.assertEqual(parse_qs(fragment.split('?', 1)[1])['code'], ['authorization-code'])
        conn.close()

    def test_mail_connections_reject_non_test_accounts(self):
        self.server.mail = MailConnections(None, {'google': object()}, [USER])
        self.assertEqual(self.post('/api/mail/list', {}, token='other')[0], 403)

    def test_link_requires_owned_checklist_and_manually_selected_sent_message(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        class FakeProvider:
            provider = 'google'
            def refresh(self, token): return 'access', token
            def revoke(self, token): return True
            def _json(self, request):
                if request.full_url.split('?')[0].endswith('/messages'):
                    return {'messages': [{'id': 'sent'}]}
                return {'id': 'sent', 'threadId': 'thread', 'labelIds': ['SENT'],
                        'internalDate': '1767268800000',
                        'payload': {'headers': [{'name': 'To', 'value': 'broker@example.test'}]}}
        vault = MailVault(os.path.join(self.tempdir.name, 'links-' + str(time.time_ns()) + '.sqlite'), os.urandom(32))
        state, _ = vault.begin(USER, 'google')
        mailbox = vault.save(vault.consume(state, 'google', user_id=USER),
                             {'refresh_token': 'private', 'address': 'user@example.test'})
        self.server.mail = MailConnections(vault, {'google': FakeProvider()}, [USER, OTHER_USER])
        self.server.followups = FollowUps(os.path.join(self.tempdir.name, 'fl-' + str(time.time_ns()) + '.sqlite'))
        self.server.verify_checklist = lambda project, key, token, id: token == 'valid' and id == entry
        body = {'mailbox_id': mailbox, 'message_id': 'sent', 'checklist_id': entry,
                'mode': 'reminder', 'consent': True}
        self.assertEqual(self.post('/api/mail/link', body, token='other')[0], 400)
        self.assertEqual(self.post('/api/mail/link', body | {'message_id': 'not-sent'})[0], 400)
        self.assertEqual(self.post('/api/mail/link', body | {'mode': 'automatic'})[0], 400)
        status, result = self.post('/api/mail/link', body)
        self.assertEqual(status, 200)
        self.assertEqual(result['due_at'], '2026-01-15T12:00:00.000000+00:00')
        self.assertEqual(self.post('/api/mail/linked', {}, token='other')[1]['links'], [])
        self.assertEqual(self.post('/api/mail/link', body)[0], 409)
        self.assertEqual(self.post('/api/mail/unlink', {'id': result['id']}, token='other')[0], 409)
        self.assertEqual(self.post('/api/mail/unlink', {'id': result['id']})[0], 200)
        self.assertEqual(self.post('/api/mail/link', body)[0], 200)
        self.server.rate.clear()
        self.assertEqual(self.post('/api/mail/disconnect', {'provider': 'google'})[0], 200)
        self.assertEqual(self.post('/api/mail/linked', {})[1]['links'][0]['state'], 'cancelled')

    def test_manual_check_requires_ownership_and_stops_on_later_message(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        link_id = '664d38a0-8962-4e15-985a-f21b2fc45535'
        vault = MailVault(os.path.join(self.tempdir.name, 'checks-' + str(time.time_ns()) + '.sqlite'), os.urandom(32))
        state, _ = vault.begin(USER, 'google')
        mailbox = vault.save(vault.consume(state, 'google', user_id=USER),
                             {'refresh_token': 'private', 'address': 'user@example.test'})
        self.server.mail = MailConnections(vault, {'google': object()}, [USER, OTHER_USER])
        self.server.followups = FollowUps(os.path.join(self.tempdir.name, 'checks-fl-' + str(time.time_ns()) + '.sqlite'))
        self.server.followups.create(id=link_id, user_id=USER, checklist_id=entry, mailbox_id=mailbox,
                                     conversation_id='thread', sent_message_id='sent', mode='reminder',
                                     sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.server.verify_checklist = lambda project, key, token, id: token == 'valid' and id == entry
        with patch.object(self.server.mail, 'check_conversation', return_value=False) as check:
            self.assertEqual(self.post('/api/mail/check', {'id': link_id}, token='other')[0], 409)
            self.assertEqual(check.call_count, 0)
            self.server.verify_checklist = lambda *args: False
            self.assertEqual(self.post('/api/mail/check', {'id': link_id})[0], 400)
            self.assertEqual(check.call_count, 0)
            self.server.verify_checklist = lambda *args: True
            self.assertEqual(self.post('/api/mail/check', {'id': link_id}), (200, {'later_message': False}))
            self.assertEqual(self.server.followups.get(USER, link_id)['state'], 'pending')
            check.side_effect = OAuthError('provider unavailable')
            self.assertEqual(self.post('/api/mail/check', {'id': link_id})[0], 502)
            self.assertEqual(self.server.followups.get(USER, link_id)['state'], 'pending')
            check.side_effect = None
            check.return_value = True
            self.assertEqual(self.post('/api/mail/check', {'id': link_id}), (200, {'later_message': True}))
            self.assertEqual(self.server.followups.get(USER, link_id)['state'], 'replied')
            self.assertEqual(self.post('/api/mail/check', {'id': link_id})[0], 409)

    def test_monitoring_requires_active_worker_ownership_and_explicit_consent(self):
        entry = '21713c8a-4840-4ee9-8c12-54829b9c9ad0'
        link_id = '664d38a0-8962-4e15-985a-f21b2fc45535'
        vault = MailVault(os.path.join(self.tempdir.name, 'monitor-' + str(time.time_ns()) + '.sqlite'), os.urandom(32))
        state, _ = vault.begin(USER, 'google')
        mailbox = vault.save(vault.consume(state, 'google', user_id=USER),
                             {'refresh_token': 'private', 'address': 'user@example.test'})
        self.server.mail = MailConnections(vault, {'google': object()}, [USER, OTHER_USER])
        self.server.followups = FollowUps(os.path.join(self.tempdir.name, 'monitor-fl-' + str(time.time_ns()) + '.sqlite'))
        self.server.followups.create(id=link_id, user_id=USER, checklist_id=entry, mailbox_id=mailbox,
                                     conversation_id='thread', sent_message_id='sent', mode='reminder',
                                     sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        body = {'id': link_id, 'enabled': True, 'consent': True}
        self.assertEqual(self.post('/api/mail/monitor', body)[0], 503)
        self.server.monitor = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), healthy=True)
        self.server.verify_checklist = lambda *args: False
        self.assertEqual(self.post('/api/mail/monitor', body | {'consent': False})[0], 400)
        self.assertEqual(self.post('/api/mail/monitor', body, token='other')[0], 409)
        self.assertEqual(self.post('/api/mail/monitor', body)[0], 400)
        self.assertEqual(self.server.followups.pending_after(''), [])
        self.server.verify_checklist = lambda *args: True
        self.assertEqual(self.post('/api/mail/monitor', body), (200, {'monitor_enabled': True}))
        self.assertEqual(len(self.server.followups.pending_after('')), 1)
        self.server.monitor = None
        self.assertEqual(self.post('/api/mail/monitor', {'id': link_id, 'enabled': False}),
                         (200, {'monitor_enabled': False}))
        self.assertEqual(self.server.followups.pending_after(''), [])

    def test_admin_requires_access_identity_and_restricts_cancellation(self):
        class FakeVerifier:
            def verify(self, token):
                return 'admin@example.test' if token == 'valid-access' else None
        self.server.admin = FakeVerifier()
        self.server.followups = FollowUps(os.path.join(self.tempdir.name, 'f-' + str(time.time_ns()) + '.sqlite'))
        self.server.followups.create(id='followup-1', user_id=USER, checklist_id='request',
                                     mailbox_id='mailbox', conversation_id='thread', mode='reminder',
                                     sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/admin')
        response = conn.getresponse(); self.assertEqual(response.status, 403); response.read()
        conn.request('GET', '/api/admin/overview', headers={'Cf-Access-Jwt-Assertion': 'valid-access'})
        response = conn.getresponse(); data = json.loads(response.read())
        self.assertEqual(response.status, 200)
        self.assertEqual(data['service']['followup_worker'], 'not running')
        self.assertEqual(data['followups'][0]['id'], 'followup-1')
        conn.close()
        body = {'id': 'followup-1', 'user_id': USER}
        headers = {'Cf-Access-Jwt-Assertion': 'valid-access'}
        self.assertEqual(self.post('/api/admin/followups/cancel', body)[0], 403)
        self.assertEqual(self.post('/api/admin/followups/cancel', body, origin='https://evil.example', extra_headers=headers)[0], 403)
        self.assertEqual(self.post('/api/admin/followups/cancel', body, extra_headers=headers)[0], 200)
        self.assertEqual(self.post('/api/admin/followups/cancel', body, extra_headers=headers)[0], 409)


class QuotaTests(unittest.TestCase):
    def test_daily_limits_survive_restart_and_reset_the_next_day(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'usage.sqlite')
            quota = api.DailyQuota(path)
            for _ in range(api.DAILY_USER_LIMIT):
                self.assertTrue(quota.allow(USER, '2026-01-01'))
            self.assertFalse(api.DailyQuota(path).allow(USER, '2026-01-01'))
            self.assertTrue(quota.allow(USER, '2026-01-02'))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_global_daily_limit_and_unavailable_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'usage.sqlite')
            quota = api.DailyQuota(path)
            for i in range(api.DAILY_TOTAL_LIMIT):
                self.assertTrue(quota.allow(str(i), '2026-01-01'))
            self.assertFalse(quota.allow('another-user', '2026-01-01'))
            os.unlink(path)
            with self.assertRaises(api.QuotaUnavailable):
                quota.allow(USER, '2026-01-01')

if __name__ == '__main__': unittest.main()
