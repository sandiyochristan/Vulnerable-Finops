"""Isolated JWT verifier. Not wired to the AWS runtime or demo backend.

Only a configured issuer, audience, JWKS endpoint and subject mapping are used.
The caller must still authenticate and authorize downstream requests separately.
"""
from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable, Mapping
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

MAX_TOKEN_BYTES = 16_384
MAX_JWKS_BYTES = 1_048_576


class VerificationError(Exception):
    """A generic failure that does not include token or claim contents."""


@dataclass(frozen=True)
class VerifiedPrincipal:
    issuer: str
    subject: str
    employee_id: str


def _https_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
                and parsed.password is None and not parsed.query and not parsed.fragment
                and parsed.port != 0)
    except ValueError:
        return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _parse_json_object(raw):
    obj = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(obj, dict):
        raise ValueError("JSON object required")
    return obj


def _parse_segment(segment):
    if not segment:
        raise ValueError("empty JWT segment")
    decoded = base64.b64decode(segment + "=" * (-len(segment) % 4), altchars=b"-_", validate=True)
    return _parse_json_object(decoded)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_jwks(url: str) -> dict:
    """Fetch only the operator-configured HTTPS URL; never follow redirects/proxies."""
    if not _https_url(url):
        raise VerificationError("Invalid JWKS configuration")
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(Request(url, headers={"Accept": "application/json"}), timeout=5) as response:
            data = response.read(MAX_JWKS_BYTES + 1)
        if len(data) > MAX_JWKS_BYTES:
            raise ValueError("JWKS too large")
        return _parse_json_object(data)
    except Exception as exc:
        raise VerificationError("Unable to retrieve trusted JWKS") from exc


class JWTVerifier:
    """Verify RS256 JWTs and map the verified subject to an employee ID.

    jwks_loader is injectable to test with ephemeral keys; do not use an
    untrusted loader in a deployment. No tokens, keys or claims are logged.
    """
    def __init__(self, *, issuer: str, audience: str, jwks_url: str,
                 subject_to_employee: Mapping[str, str], required_claims: Mapping[str, str],
                 max_lifetime_seconds: int = 3600, jwks_loader: Callable[[str], dict] = fetch_jwks):
        if not _https_url(issuer) or not _https_url(jwks_url):
            raise ValueError("Issuer and JWKS URL must be configured HTTPS URLs")
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError("A nonempty audience is required")
        if type(max_lifetime_seconds) is not int or not 1 <= max_lifetime_seconds <= 86400:
            raise ValueError("Invalid maximum token lifetime")
        if not subject_to_employee or not required_claims:
            raise ValueError("Explicit subject mapping and required claims are required")
        for mapping in (subject_to_employee, required_claims):
            if any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip() for k, v in mapping.items()):
                raise ValueError("Mapping keys and values must be nonempty strings")
        if any(key in {"iss", "aud", "sub", "exp", "iat", "nbf"} for key in required_claims):
            raise ValueError("Required claims must not override standard claims")
        self.issuer = issuer
        self.audience = audience
        self.jwks_url = jwks_url
        self.subject_to_employee = MappingProxyType(dict(subject_to_employee))
        self.required_claims = MappingProxyType(dict(required_claims))
        self.max_lifetime_seconds = max_lifetime_seconds
        self.jwks_loader = jwks_loader

    def verify_bearer(self, authorization: str) -> VerifiedPrincipal:
        try:
            if not isinstance(authorization, str) or len(authorization) > MAX_TOKEN_BYTES:
                raise ValueError("invalid authorization")
            scheme, separator, token = authorization.partition(" ")
            if scheme.lower() != "bearer" or not separator or not token or any(c.isspace() for c in token):
                raise ValueError("invalid authorization")
            header_segment, payload_segment, signature_segment = token.split(".")
            header = _parse_segment(header_segment)
            _parse_segment(payload_segment)
            if not signature_segment or header.get("alg") != "RS256":
                raise ValueError("invalid JWT algorithm")
            if any(field in header for field in ("jku", "jwk", "x5u", "x5c", "crit", "b64")):
                raise ValueError("untrusted JWT key header")
            kid = header.get("kid")
            if not isinstance(kid, str) or not kid or len(kid) > 256:
                raise ValueError("invalid key identifier")
            jwks = self.jwks_loader(self.jwks_url)
            keys = jwks.get("keys") if isinstance(jwks, dict) else None
            if not isinstance(keys, list) or len(keys) > 100:
                raise ValueError("invalid JWKS")
            matches = [item for item in keys if isinstance(item, dict) and item.get("kid") == kid]
            if len(matches) != 1:
                raise ValueError("ambiguous or unknown key")
            candidate = matches[0]
            if (candidate.get("kty") != "RSA" or candidate.get("alg") not in (None, "RS256")
                    or candidate.get("use") not in (None, "sig")
                    or any(k in candidate for k in ("d", "p", "q", "dp", "dq", "qi", "oth"))):
                raise ValueError("invalid signing key")
            if "key_ops" in candidate and (not isinstance(candidate["key_ops"], list) or "verify" not in candidate["key_ops"]):
                raise ValueError("invalid key operations")
            key = jwt.PyJWK.from_dict(candidate, algorithm="RS256").key
            if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
                raise ValueError("weak or invalid key")
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=self.issuer, audience=self.audience,
                                options={"require": ["iss", "aud", "sub", "exp", "iat", "nbf"]})
            if any(type(claims[name]) is not int for name in ("exp", "iat", "nbf")):
                raise ValueError("invalid JWT timestamp type")
            if (claims["exp"] <= claims["iat"] or claims["nbf"] > claims["exp"]
                    or claims["exp"] - claims["iat"] > self.max_lifetime_seconds):
                raise ValueError("invalid token lifetime")
            if any(claims.get(name) != value for name, value in self.required_claims.items()):
                raise ValueError("required claim mismatch")
            subject = claims["sub"]
            if not isinstance(subject, str) or not subject or len(subject) > 256:
                raise ValueError("invalid subject")
            employee_id = self.subject_to_employee.get(subject)
            if employee_id is None:
                raise ValueError("unmapped subject")
            return VerifiedPrincipal(issuer=self.issuer, subject=subject, employee_id=employee_id)
        except Exception as exc:
            raise VerificationError("Identity verification failed") from None
