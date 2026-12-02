import io
import json
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from mail_oauth import MailOAuth, OAuthError, PROVIDERS


class Response(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return Response(json.dumps(value).encode())


class OAuthTests(unittest.TestCase):
    def test_authorization_uses_pkce_and_fixed_callback(self):
        for provider in PROVIDERS:
            oauth = MailOAuth(provider, 'client', 'secret', 'https://app.example')
            url = oauth.authorization_url('state', 'challenge')
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query['code_challenge_method'], ['S256'])
            self.assertEqual(query['redirect_uri'], [f'https://app.example/api/mail/oauth/{provider}/callback'])
            self.assertNotIn('secret', url)

    def test_token_exchange_checks_scopes_and_reads_provider_profile(self):
        for provider, profile in [('google', {'emailAddress': 'user@example.test'}),
                                  ('microsoft', {'id': 'account-id', 'mail': 'user@example.test'})]:
            with self.subTest(provider=provider):
                settings = PROVIDERS[provider]
                tokens = {'token_type': 'Bearer', 'access_token': 'access',
                          'refresh_token': 'refresh', 'scope': ' '.join(settings['scopes'])}
                opener = Opener(tokens, profile)
                oauth = MailOAuth(provider, 'client', 'secret', 'https://app.example', opener)
                result = oauth.exchange('code', 'v' * 64)
                self.assertEqual(result['address'], 'user@example.test')
                self.assertEqual(result['refresh_token'], 'refresh')
                self.assertNotIn('access_token', result)
                self.assertEqual(opener.requests[1].get_header('Authorization'), 'Bearer access')
                self.assertEqual(opener.requests[0].full_url, settings['token'])

    def test_insufficient_consent_and_provider_failure_are_rejected(self):
        token = {'token_type': 'Bearer', 'access_token': 'access', 'refresh_token': 'refresh', 'scope': ''}
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', Opener(token))
        with self.assertRaises(OAuthError):
            oauth.exchange('code', 'v' * 64)
        error = HTTPError('https://provider.test', 400, 'credential detail', {}, None)
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', Opener(error))
        with self.assertRaisesRegex(OAuthError, '^Mailbox provider request failed\\.$'):
            oauth.exchange('code', 'v' * 64)

    def test_microsoft_accepts_short_graph_scope_names(self):
        token = {'token_type': 'Bearer', 'access_token': 'access', 'refresh_token': 'refresh',
                 'scope': 'User.Read Mail.Read Mail.Send'}
        oauth = MailOAuth('microsoft', 'client', 'secret', 'https://app.example',
                          Opener(token, {'id': 'id', 'mail': 'user@example.test'}))
        self.assertEqual(oauth.exchange('code', 'v' * 64)['address'], 'user@example.test')

    def test_invalid_token_type_is_rejected(self):
        token = {'token_type': None, 'access_token': 'access', 'refresh_token': 'refresh', 'scope': ''}
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', Opener(token))
        with self.assertRaises(OAuthError):
            oauth.exchange('code', 'v' * 64)

    def test_refresh_preserves_or_rotates_refresh_token(self):
        for provider, token in [('google', {'access_token': 'access', 'token_type': 'Bearer'}),
                                ('microsoft', {'access_token': 'access', 'token_type': 'Bearer',
                                               'refresh_token': 'new-refresh'})]:
            oauth = MailOAuth(provider, 'client', 'secret', 'https://app.example', Opener(token))
            access, refresh = oauth.refresh('old-refresh')
            self.assertEqual(access, 'access')
            self.assertEqual(refresh, 'new-refresh' if provider == 'microsoft' else 'old-refresh')

    def test_requires_https_origin_and_credentials(self):
        for origin in ('http://app.example', 'https://app.example/path', 'https://app.example?x=1'):
            with self.assertRaises(ValueError):
                MailOAuth('google', 'client', 'secret', origin)
        with self.assertRaises(ValueError):
            MailOAuth('google', 'client', '', 'https://app.example')

    def test_google_revocation_uses_post_and_hides_provider_errors(self):
        opener = Opener({})
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', opener)
        self.assertTrue(oauth.revoke('refresh-token'))
        request = opener.requests[0]
        self.assertEqual(request.full_url, 'https://oauth2.googleapis.com/revoke')
        self.assertEqual(parse_qs(request.data.decode()), {'token': ['refresh-token']})
        error = HTTPError('https://provider.test', 400, 'credential detail', {}, None)
        oauth = MailOAuth('google', 'client', 'secret', 'https://app.example', Opener(error))
        with self.assertRaisesRegex(OAuthError, '^Mailbox provider could not revoke access\\.$'):
            oauth.revoke('refresh-token')

    def test_microsoft_does_not_revoke_all_signin_sessions(self):
        opener = Opener()
        oauth = MailOAuth('microsoft', 'client', 'secret', 'https://app.example', opener)
        self.assertFalse(oauth.revoke('refresh-token'))
        self.assertEqual(opener.requests, [])


if __name__ == '__main__':
    unittest.main()
