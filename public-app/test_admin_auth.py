import io
import json
import time
import unittest
from urllib.error import URLError

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from admin_auth import AdminAuthUnavailable, AdminVerifier

ISSUER = 'https://example.cloudflareaccess.com'
AUDIENCE = 'a' * 64


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


class Opener:
    def __init__(self, body):
        self.body = body
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        if isinstance(self.body, Exception):
            raise self.body
        return Response(json.dumps(self.body).encode())


class AdminAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
        cls.jwk['kid'] = 'key1'

    def setUp(self):
        self.opener = Opener({'keys': [self.jwk]})
        self.verifier = AdminVerifier(ISSUER, AUDIENCE, ['admin@example.test'], self.opener)

    def token(self, *, key=None, **claims):
        values = {'iss': ISSUER, 'aud': AUDIENCE, 'exp': int(time.time()) + 600,
                  'email': 'admin@example.test'}
        values.update(claims)
        return jwt.encode(values, key or self.key, algorithm='RS256', headers={'kid': 'key1'})

    def test_requires_valid_signature_audience_issuer_expiry_and_allowlisted_identity(self):
        self.assertEqual(self.verifier.verify(self.token()), 'admin@example.test')
        for token in (self.token(key=self.other_key), self.token(aud='wrong'),
                      self.token(iss='https://other.cloudflareaccess.com'),
                      self.token(exp=int(time.time()) - 1), self.token(email='other@example.test'),
                      'invalid'):
            with self.subTest(token=token[:20]):
                self.assertIsNone(self.verifier.verify(token))
        self.assertEqual(self.opener.calls, 1)

    def test_rejects_unsigned_and_unknown_keys(self):
        token = jwt.encode({'iss': ISSUER, 'aud': AUDIENCE, 'exp': int(time.time()) + 60,
                            'email': 'admin@example.test'}, key='', algorithm='none')
        self.assertIsNone(self.verifier.verify(token))
        token = jwt.encode({'iss': ISSUER, 'aud': AUDIENCE, 'exp': int(time.time()) + 60,
                            'email': 'admin@example.test'}, self.key, algorithm='RS256', headers={'kid': 'unknown'})
        self.assertIsNone(self.verifier.verify(token))

    def test_fails_closed_when_access_keys_are_unavailable(self):
        verifier = AdminVerifier(ISSUER, AUDIENCE, ['admin@example.test'], Opener(URLError('offline')))
        with self.assertRaises(AdminAuthUnavailable):
            verifier.verify(self.token())

    def test_configuration_rejects_untrusted_issuer_and_empty_allowlist(self):
        with self.assertRaises(ValueError):
            AdminVerifier('https://attacker.example', AUDIENCE, ['admin@example.test'])
        with self.assertRaises(ValueError):
            AdminVerifier(ISSUER, AUDIENCE, [])


if __name__ == '__main__':
    unittest.main()
