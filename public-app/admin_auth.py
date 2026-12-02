"""Verify Cloudflare Access application tokens and an explicit administrator allowlist."""

import json
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import jwt


class AdminAuthUnavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AdminVerifier:
    def __init__(self, issuer, audience, emails, opener=None):
        if not re.fullmatch(r'https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com', issuer):
            raise ValueError('Admin Access issuer must be the configured Cloudflare team domain.')
        if not isinstance(audience, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,256}', audience):
            raise ValueError('Admin Access audience is required.')
        self.emails = {email.strip().casefold() for email in emails if email.strip()}
        if not self.emails or any('@' not in email or any(c.isspace() for c in email) for email in self.emails):
            raise ValueError('An explicit administrator email allowlist is required.')
        self.issuer, self.audience = issuer, audience
        self.opener = opener or build_opener(NoRedirect())
        self.keys = {}
        self.last_fetch = 0
        self.lock = threading.Lock()

    def _key(self, kid):
        with self.lock:
            now = time.monotonic()
            if not self.last_fetch or now - self.last_fetch >= 300 or (kid not in self.keys and now - self.last_fetch >= 60):
                try:
                    request = Request(self.issuer + '/cdn-cgi/access/certs', headers={'Accept': 'application/json'})
                    with self.opener.open(request, timeout=8) as response:
                        raw = response.read(65537)
                    if len(raw) > 65536:
                        raise ValueError()
                    document = json.loads(raw)
                    if not isinstance(document, dict) or not isinstance(document.get('keys'), list):
                        raise ValueError()
                    keys = {}
                    for item in document['keys']:
                        if (isinstance(item, dict) and item.get('kty') == 'RSA'
                                and isinstance(item.get('kid'), str) and 1 <= len(item['kid']) <= 256
                                and item.get('alg', 'RS256') == 'RS256'):
                            keys[item['kid']] = jwt.PyJWK.from_dict(item, algorithm='RS256').key
                    if not keys:
                        raise ValueError()
                except HTTPError as exc:
                    exc.close()
                    raise AdminAuthUnavailable('Access verification is unavailable.') from None
                except (URLError, OSError, TimeoutError, ValueError, KeyError, TypeError, jwt.PyJWTError):
                    raise AdminAuthUnavailable('Access verification is unavailable.') from None
                self.keys, self.last_fetch = keys, now
            return self.keys.get(kid)

    def verify(self, token):
        if not isinstance(token, str) or len(token) > 8192:
            return None
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get('kid')
            if header.get('alg') != 'RS256' or not isinstance(kid, str) or not 1 <= len(kid) <= 256:
                return None
            key = self._key(kid)
            if not key:
                return None
            claims = jwt.decode(token, key, algorithms=['RS256'], issuer=self.issuer, audience=self.audience,
                                options={'require': ['exp', 'iss', 'aud']})
            email = claims.get('email')
            return email.casefold() if isinstance(email, str) and email.casefold() in self.emails else None
        except jwt.PyJWTError:
            return None
