"""Google and Microsoft OAuth helpers."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class OAuthError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PROVIDERS = {
    'google': {
        'authorize': 'https://accounts.google.com/o/oauth2/v2/auth',
        'token': 'https://oauth2.googleapis.com/token',
        'profile': 'https://gmail.googleapis.com/gmail/v1/users/me/profile',
        'scopes': ('https://www.googleapis.com/auth/gmail.readonly',
                   'https://www.googleapis.com/auth/gmail.send'),
    },
    'microsoft': {
        'authorize': 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize',
        'token': 'https://login.microsoftonline.com/common/oauth2/v2.0/token',
        'profile': 'https://graph.microsoft.com/v1.0/me?$select=id,mail,userPrincipalName',
        'scopes': ('offline_access', 'https://graph.microsoft.com/User.Read',
                   'https://graph.microsoft.com/Mail.Read', 'https://graph.microsoft.com/Mail.Send'),
    },
}


class MailOAuth:
    def __init__(self, provider, client_id, client_secret, origin, opener=None):
        if provider not in PROVIDERS:
            raise ValueError('Unsupported mailbox provider.')
        parts = urlsplit(origin)
        if (parts.scheme != 'https' or not parts.hostname or parts.path or parts.query or parts.fragment
                or parts.username or parts.password):
            raise ValueError('An exact HTTPS origin is required.')
        if not client_id or not client_secret:
            raise ValueError('OAuth client credentials are required.')
        self.provider = provider
        self.settings = PROVIDERS[provider]
        self.client_id = client_id
        self.client_secret = client_secret
        self.callback = origin + '/api/mail/oauth/' + provider + '/callback'
        self.opener = opener or build_opener(NoRedirect())

    def authorization_url(self, state, challenge):
        params = {
            'client_id': self.client_id, 'redirect_uri': self.callback, 'response_type': 'code',
            'scope': ' '.join(self.settings['scopes']), 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256',
        }
        if self.provider == 'google':
            params.update(access_type='offline', prompt='consent')
        return self.settings['authorize'] + '?' + urlencode(params)

    def _json(self, request):
        try:
            with self.opener.open(request, timeout=15) as response:
                body = response.read(65537)
                if len(body) > 65536:
                    raise OAuthError('Mailbox provider response was too large.')
                data = json.loads(body)
        except HTTPError as exc:
            exc.close()
            raise OAuthError('Mailbox provider request failed.') from None
        except (URLError, OSError, TimeoutError, ValueError):
            raise OAuthError('Mailbox provider request failed.') from None
        if not isinstance(data, dict):
            raise OAuthError('Invalid mailbox provider response.')
        return data

    def exchange(self, code, verifier):
        if (not isinstance(code, str) or not code or len(code) > 4096
                or not isinstance(verifier, str) or not 43 <= len(verifier) <= 128):
            raise OAuthError('Invalid authorization response.')
        body = urlencode({
            'grant_type': 'authorization_code', 'code': code, 'code_verifier': verifier,
            'client_id': self.client_id, 'client_secret': self.client_secret, 'redirect_uri': self.callback,
        }).encode()
        token = self._json(Request(self.settings['token'], data=body, headers={
            'Accept': 'application/json', 'Content-Type': 'application/x-www-form-urlencoded',
        }))
        access, refresh, scope, token_type = (token.get('access_token'), token.get('refresh_token'),
                                              token.get('scope'), token.get('token_type'))
        if (not isinstance(access, str) or not access or len(access) > 16384
                or any(ord(char) < 33 or ord(char) > 126 for char in access)
                or not isinstance(refresh, str) or not refresh or len(refresh) > 16384
                or not isinstance(scope, str) or not isinstance(token_type, str)
                or token_type.lower() != 'bearer'):
            raise OAuthError('Mailbox provider did not grant the required access.')
        granted = {item.casefold() for item in scope.split()}
        required = {item.casefold() for item in self.settings['scopes'] if item != 'offline_access'}
        if self.provider == 'microsoft':
            granted |= {'https://graph.microsoft.com/' + item for item in granted if '://' not in item}
        if not required.issubset(granted):
            raise OAuthError('Mailbox provider did not grant the required access.')
        profile = self._json(Request(self.settings['profile'], headers={
            'Accept': 'application/json', 'Authorization': 'Bearer ' + access,
        }))
        if self.provider == 'google':
            subject = address = profile.get('emailAddress')
        else:
            subject = profile.get('id')
            address = profile.get('mail') or profile.get('userPrincipalName')
        if (not isinstance(subject, str) or not subject or len(subject) > 512
                or not isinstance(address, str) or len(address) > 254 or '@' not in address
                or any(ord(char) < 33 or ord(char) == 127 for char in address)):
            raise OAuthError('Mailbox provider did not return a usable account.')
        return {'subject': subject, 'address': address, 'refresh_token': refresh}

    def refresh(self, refresh_token):
        if not isinstance(refresh_token, str) or not refresh_token or len(refresh_token) > 16384:
            raise OAuthError('Mailbox authorization is invalid.')
        fields = {'grant_type': 'refresh_token', 'refresh_token': refresh_token,
                  'client_id': self.client_id, 'client_secret': self.client_secret}
        if self.provider == 'microsoft':
            fields['scope'] = ' '.join(self.settings['scopes'])
        token = self._json(Request(self.settings['token'], data=urlencode(fields).encode(), headers={
            'Accept': 'application/json', 'Content-Type': 'application/x-www-form-urlencoded',
        }))
        access, rotated, token_type = token.get('access_token'), token.get('refresh_token', refresh_token), token.get('token_type')
        if (not isinstance(access, str) or not access or len(access) > 16384
                or any(ord(char) < 33 or ord(char) > 126 for char in access)
                or not isinstance(rotated, str) or not rotated or len(rotated) > 16384
                or not isinstance(token_type, str) or token_type.lower() != 'bearer'):
            raise OAuthError('Mailbox provider did not return valid credentials.')
        return access, rotated

    def revoke(self, refresh_token):
        if self.provider != 'google':
            return False
        if not isinstance(refresh_token, str) or not refresh_token or len(refresh_token) > 16384:
            raise OAuthError('Mailbox authorization is invalid.')
        request = Request('https://oauth2.googleapis.com/revoke',
                          data=urlencode({'token': refresh_token}).encode(), headers={
                              'Content-Type': 'application/x-www-form-urlencoded',
                          })
        try:
            with self.opener.open(request, timeout=15) as response:
                if response.status != 200:
                    raise OAuthError('Mailbox provider could not revoke access.')
        except HTTPError as exc:
            exc.close()
            raise OAuthError('Mailbox provider could not revoke access.') from None
        except (URLError, OSError, TimeoutError):
            raise OAuthError('Mailbox provider could not revoke access.') from None
        return True
