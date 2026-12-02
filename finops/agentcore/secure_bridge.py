"""Opt-in prototype: verify an IdP JWT, sign a bound backend assertion over TLS.

The finance backend currently uses synthetic users and a local SQLite replay
store. This is not production-ready identity, key management, or deployment.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import ssl
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from identity_verifier import JWTVerifier, VerificationError
from routing import ACTIONS, InvalidPayload, NoRedirect, payment_request, validate_payload

PATH_PATTERN = re.compile(r"/api/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*\Z")
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _valid_label(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and not any(ord(c) < 32 for c in value)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate configuration key")
        result[key] = value
    return result


def _read_mapping(path):
    with open(path, "rb") as file:
        raw = file.read(65_537)
    if len(raw) > 65_536:
        raise ValueError("Configuration file too large")
    result = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(result, dict) or not result:
        raise ValueError("Configuration mapping must be nonempty")
    return result


def _read_private_key(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("Signing key must be a private regular file")
        with os.fdopen(fd, "rb", closefd=False) as file:
            raw = file.read(65_537)
        if len(raw) > 65_536:
            raise ValueError("Signing key file too large")
        key = serialization.load_pem_private_key(raw, password=None)
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("Signing key must be RSA, at least 2048 bits")
        return key
    finally:
        os.close(fd)


def _base_url(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or parsed.path not in ("", "/") or parsed.port == 0):
            raise ValueError("Invalid backend URL")
        return url.rstrip("/")
    except (TypeError, ValueError) as exc:
        raise ValueError("Backend URL must be an HTTPS origin") from exc


class AssertionSigner:
    def __init__(self, private_key, kid: str, issuer: str, audience: str):
        if not isinstance(private_key, RSAPrivateKey) or private_key.key_size < 2048:
            raise ValueError("Signing key must be RSA, at least 2048 bits")
        if not isinstance(kid, str) or not ID_PATTERN.fullmatch(kid):
            raise ValueError("Invalid signing key ID")
        if not _valid_label(issuer) or not _valid_label(audience):
            raise ValueError("Invalid assertion issuer or audience")
        self.private_key, self.kid, self.issuer, self.audience = private_key, kid, issuer, audience

    def issue(self, employee: str, method: str, path: str, body: bytes) -> str:
        if not isinstance(employee, str) or not ID_PATTERN.fullmatch(employee):
            raise ValueError("Invalid employee mapping")
        if method not in {"GET", "POST", "PATCH"} or not PATH_PATTERN.fullmatch(path) or not isinstance(body, bytes):
            raise ValueError("Invalid request binding")
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": self.audience, "sub": employee, "iat": now,
                  "nbf": now, "exp": now + 30, "jti": secrets.token_urlsafe(24),
                  "htm": method, "htu": path, "body_sha256": hashlib.sha256(body).hexdigest()}
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": self.kid, "typ": "JWT"})


class SecureBackend:
    def __init__(self, base_url: str, signer: AssertionSigner, ca_file: str | None = None):
        self.base_url = _base_url(base_url)
        self.signer = signer
        context = ssl.create_default_context(cafile=ca_file)
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))

    def execute(self, employee: str, request: dict) -> tuple[int, object]:
        method, path, body = payment_request(request)
        token = self.signer.issue(employee, method, path, body)
        outbound = Request(self.base_url + path, method=method, data=body if method != "GET" else None,
                           headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                    "Accept": "application/json"})
        try:
            with self.opener.open(outbound, timeout=5) as response:
                raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ValueError("Response too large")
            return 200, json.loads(raw)
        except HTTPError as exc:
            status = exc.code if 400 <= exc.code < 500 else 502
            exc.close()
            return status, None
        except (URLError, TimeoutError, OSError, ValueError, UnicodeError):
            return 502, None


class SecureBridge:
    def __init__(self, verifier: JWTVerifier, backend: SecureBackend):
        self.verifier, self.backend = verifier, backend

    def route(self, payload: object, authorization: str) -> tuple[int, dict]:
        try:
            principal = self.verifier.verify_bearer(authorization)
        except VerificationError:
            return 401, {"ok": False, "error": "unauthorized"}
        try:
            request = validate_payload(payload)
        except InvalidPayload:
            return 400, {"ok": False, "error": "invalid_payload"}
        if request["action"] == "capabilities":
            return 200, {"ok": True, "mode": "assertion_prototype", "actions": sorted(ACTIONS),
                         "message": "Synthetic finance backend only; not production ready."}
        try:
            status, data = self.backend.execute(principal.employee_id, request)
        except Exception:
            return 502, {"ok": False, "error": "backend_request_failed"}
        if status != 200:
            return status, {"ok": False, "error": "backend_request_failed"}
        return 200, {"ok": True, "mode": "assertion_prototype", "action": request["action"], "data": data}


def bridge_from_environment(env) -> SecureBridge:
    names = ["FINOPS_IDP_ISSUER", "FINOPS_IDP_AUDIENCE", "FINOPS_IDP_JWKS_URL",
             "FINOPS_IDP_SUBJECT_MAP_FILE", "FINOPS_IDP_REQUIRED_CLAIMS_FILE", "FINOPS_BRIDGE_KEY_FILE",
             "FINOPS_BRIDGE_KEY_ID", "FINOPS_BRIDGE_ISSUER", "FINOPS_BRIDGE_AUDIENCE", "FINOPS_FINANCE_URL"]
    if any(not env.get(name) for name in names):
        raise ValueError("Incomplete assertion bridge configuration")
    subjects = _read_mapping(env["FINOPS_IDP_SUBJECT_MAP_FILE"])
    if any(not isinstance(employee, str) or not ID_PATTERN.fullmatch(employee) for employee in subjects.values()):
        raise ValueError("Invalid active employee mapping")
    verifier = JWTVerifier(issuer=env["FINOPS_IDP_ISSUER"], audience=env["FINOPS_IDP_AUDIENCE"],
                           jwks_url=env["FINOPS_IDP_JWKS_URL"], subject_to_employee=subjects,
                           required_claims=_read_mapping(env["FINOPS_IDP_REQUIRED_CLAIMS_FILE"]))
    signer = AssertionSigner(_read_private_key(env["FINOPS_BRIDGE_KEY_FILE"]), env["FINOPS_BRIDGE_KEY_ID"],
                             env["FINOPS_BRIDGE_ISSUER"], env["FINOPS_BRIDGE_AUDIENCE"])
    backend = SecureBackend(env["FINOPS_FINANCE_URL"], signer, env.get("FINOPS_FINANCE_CA_FILE") or None)
    return SecureBridge(verifier, backend)
