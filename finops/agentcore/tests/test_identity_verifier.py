"""Cryptographic verifier tests using ephemeral test keys, never real credentials."""
import base64
import io
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from identity_verifier import JWTVerifier, VerificationError, fetch_jwks

ISSUER = "https://id.example.test/issuer"
AUDIENCE = "finance-runtime"
JWKS_URL = "https://id.example.test/keys"


class IdentityVerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private.public_key()))
        cls.public_jwk.update({"kid": "key-1", "use": "sig", "alg": "RS256"})

    def setUp(self):
        self.fetched_urls = []
        self.keys = {"keys": [dict(self.public_jwk)]}
        def load(url):
            self.fetched_urls.append(url)
            return self.keys
        self.subject_mapping = {"trusted-subject": "employee-123"}
        self.verifier = JWTVerifier(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL,
                                    subject_to_employee=self.subject_mapping, required_claims={"token_use": "access"},
                                    jwks_loader=load)
        self.now = int(time.time())
        self.claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "trusted-subject", "iat": self.now - 1,
                       "nbf": self.now - 1, "exp": self.now + 300, "token_use": "access"}

    def token(self, claims=None, private=None, headers=None):
        return jwt.encode(claims if claims is not None else self.claims, private or self.private,
                          algorithm="RS256", headers=headers if headers is not None else {"kid": "key-1"})

    def rejected(self, token):
        with self.assertRaises(VerificationError) as raised:
            self.verifier.verify_bearer("Bearer " + token)
        self.assertEqual(str(raised.exception), "Identity verification failed")

    def test_valid_subject_maps_from_verified_issuer_subject_only(self):
        self.subject_mapping["trusted-subject"] = "changed-after-construction"
        claims = {**self.claims, "employee_id": "admin", "role": "admin"}
        principal = self.verifier.verify_bearer("Bearer " + self.token(claims))
        self.assertEqual((principal.issuer, principal.subject, principal.employee_id),
                         (ISSUER, "trusted-subject", "employee-123"))
        self.assertEqual(self.fetched_urls, [JWKS_URL])

    def test_signature_issuer_audience_and_token_use(self):
        self.rejected(self.token(private=self.other_private))
        for changed in [{"iss": "https://other.example.test"}, {"aud": "other"}, {"token_use": "id"},
                        {"sub": "unmapped"}, {"sub": ""}]:
            with self.subTest(changed=changed):
                self.rejected(self.token({**self.claims, **changed}))

    def test_timestamps_required_and_not_coerced(self):
        for changed in [{"exp": self.now - 1}, {"nbf": self.now + 600}, {"iat": self.now + 600},
                        {"exp": str(self.now + 100)}, {"iat": True}, {"exp": self.now + 7200}]:
            with self.subTest(changed=changed):
                self.rejected(self.token({**self.claims, **changed}))
        for key in ["iss", "aud", "sub", "exp", "iat", "nbf", "token_use"]:
            missing = {k: v for k, v in self.claims.items() if k != key}
            with self.subTest(missing=key):
                self.rejected(self.token(missing))

    def test_untrusted_header_key_sources_are_never_loaded(self):
        for headers in [{"kid": "key-1", "jku": "https://evil.test/keys"},
                        {"kid": "key-1", "jwk": self.public_jwk}, {"kid": "key-1", "x5u": "https://evil.test"},
                        {"kid": "key-1", "crit": []}, {"kid": "unknown"}, {}]:
            with self.subTest(headers=headers):
                self.fetched_urls.clear()
                self.rejected(self.token(headers=headers))
                if "unknown" != headers.get("kid"):
                    self.assertEqual(self.fetched_urls, [])

    def test_algorithm_confusion_is_rejected_before_key_lookup(self):
        token = jwt.encode(self.claims, "local-test-secret-not-a-real-credential", algorithm="HS256", headers={"kid": "key-1"})
        self.rejected(token)
        self.assertEqual(self.fetched_urls, [])

    def test_invalid_or_ambiguous_jwks(self):
        for keys in [[], [self.public_jwk, self.public_jwk], [{**self.public_jwk, "use": "enc"}],
                     [{**self.public_jwk, "alg": "RS512"}], [{**self.public_jwk, "d": "private"}],
                     [{**self.public_jwk, "key_ops": ["sign"]}]]:
            self.keys = {"keys": keys}
            self.rejected(self.token())
        weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        weak_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(weak.public_key()))
        weak_key.update({"kid": "key-1", "alg": "RS256"})
        self.keys = {"keys": [weak_key]}
        self.rejected(self.token(private=weak))

    def test_malformed_duplicate_or_oversized_input(self):
        for authorization in ["", "Basic blah", "Bearer ", "Bearer x.y.z", "Bearer " + "x" * 17000]:
            with self.subTest(authorization=authorization[:20]):
                with self.assertRaises(VerificationError):
                    self.verifier.verify_bearer(authorization)
        def b64(raw):
            return base64.urlsafe_b64encode(raw).decode().rstrip("=")
        header = b64(b'{"alg":"RS256","kid":"key-1","kid":"key-1"}')
        body = b64(json.dumps(self.claims).encode())
        message = (header + "." + body).encode()
        signature = self.private.sign(message, padding.PKCS1v15(), hashes.SHA256())
        self.rejected(header + "." + body + "." + b64(signature))

    def test_configuration_and_bounded_jwks_transport(self):
        for url in ["http://id.example.test/keys", "https://user:password@id.test/keys", "https://id.test/keys?x=1"]:
            with self.assertRaises(ValueError):
                JWTVerifier(issuer=ISSUER, audience=AUDIENCE, jwks_url=url, subject_to_employee={"a": "b"},
                            required_claims={"token_use": "access"})
        class Opener:
            def __init__(self, data):
                self.data = data
            def open(self, request, timeout):
                self.request = request
                self.timeout = timeout
                return io.BytesIO(self.data)
        opener = Opener(json.dumps(self.keys).encode())
        with patch("identity_verifier.build_opener", return_value=opener):
            self.assertEqual(fetch_jwks(JWKS_URL), self.keys)
            self.assertEqual(opener.request.full_url, JWKS_URL)
            self.assertEqual(opener.timeout, 5)
        with patch("identity_verifier.build_opener", return_value=Opener(b" " * 1_048_577)):
            with self.assertRaises(VerificationError):
                fetch_jwks(JWKS_URL)
        with patch("identity_verifier.build_opener", return_value=Opener(b'{"keys":[],"keys":[]}')):
            with self.assertRaises(VerificationError):
                fetch_jwks(JWKS_URL)


if __name__ == "__main__":
    unittest.main()
