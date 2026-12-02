"""Prototype service assertions for a local finance API; not a production gateway."""
import base64
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3
import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import HTTPException, Request


class InvalidAssertion(ValueError):
    pass


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidAssertion("duplicate JSON field")
        result[key] = value
    return result


def decode_json_segment(segment):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise InvalidAssertion("bad JWT encoding")
    raw = base64.b64decode(segment + "=" * (-len(segment) % 4), altchars=b"-_", validate=True)
    result = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(result, dict):
        raise InvalidAssertion("JWT segment must be an object")
    return result


@dataclass(frozen=True)
class AssertionConfig:
    issuer: str
    audience: str
    keys: dict

    @classmethod
    def from_environment(cls, env):
        issuer = env.get("FINOPS_ASSERTION_ISSUER", "")
        audience = env.get("FINOPS_ASSERTION_AUDIENCE", "")
        path = env.get("FINOPS_ASSERTION_KEYS_FILE", "")
        if not issuer or not audience or not path:
            raise ValueError("assertion mode requires issuer, audience and keys file")
        with open(path, encoding="utf-8") as file:
            keys = json.load(file, object_pairs_hook=unique_object)
        if not isinstance(keys, dict) or not keys:
            raise ValueError("assertion keys file must contain a nonempty kid-to-PEM object")
        return cls(issuer=issuer, audience=audience, keys=keys)


class AssertionVerifier:
    def __init__(self, config, db_path, employees):
        if not config.issuer or not config.audience or not config.keys:
            raise ValueError("assertion configuration cannot be empty")
        self.issuer = config.issuer
        self.audience = config.audience
        self.db_path = db_path
        self.employees = frozenset(employees)
        self.keys = {}
        for kid, pem in config.keys.items():
            if not isinstance(kid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", kid) or not isinstance(pem, str):
                raise ValueError("invalid assertion key configuration")
            key = serialization.load_pem_public_key(pem.encode("ascii"))
            if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
                raise ValueError("assertion key must be an RSA public key of at least 2048 bits")
            self.keys[kid] = key

    async def authenticate(self, request: Request):
        try:
            if request.headers.getlist("x-user") or len(request.headers.getlist("authorization")) != 1:
                raise InvalidAssertion("invalid identity headers")
            authorization = request.headers["authorization"]
            if not authorization.startswith("Bearer "):
                raise InvalidAssertion("bearer assertion required")
            token = authorization[7:]
            if len(token) > 8192:
                raise InvalidAssertion("assertion too large")
            parts = token.split(".")
            if len(parts) != 3:
                raise InvalidAssertion("malformed assertion")
            header = decode_json_segment(parts[0])
            decode_json_segment(parts[1])  # Reject ambiguous duplicate claim names before verification.
            if set(header) - {"alg", "kid", "typ"} or header.get("alg") != "RS256":
                raise InvalidAssertion("untrusted JWT header")
            if "typ" in header and header["typ"] != "JWT":
                raise InvalidAssertion("invalid type")
            key = self.keys.get(header.get("kid"))
            if key is None:
                raise InvalidAssertion("untrusted key")
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=self.issuer, audience=self.audience,
                options={"require": ["iss", "aud", "sub", "iat", "nbf", "exp", "jti", "htm", "htu", "body_sha256"], "strict_aud": True})
            if any(type(claims[name]) is not int for name in ("iat", "nbf", "exp")):
                raise InvalidAssertion("times must be integer seconds")
            now_seconds = int(time.time())
            if not (claims["iat"] <= claims["nbf"] <= now_seconds < claims["exp"] and 0 < claims["exp"] - claims["iat"] <= 60):
                raise InvalidAssertion("invalid assertion lifetime")
            subject = claims["sub"]
            if not isinstance(subject, str) or subject not in self.employees:
                raise InvalidAssertion("unknown employee")
            jti = claims["jti"]
            if not isinstance(jti, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22,128}", jti):
                raise InvalidAssertion("invalid assertion identifier")
            raw_path = request.scope.get("raw_path", b"")
            path = raw_path.decode("ascii")
            if request.scope.get("query_string") or not re.fullmatch(r"/api/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path):
                raise InvalidAssertion("invalid request target")
            if path != request.scope["path"] or claims["htu"] != path or claims["htm"] != request.method:
                raise InvalidAssertion("request target mismatch")
            body_hash = hashlib.sha256(await request.body()).hexdigest()
            if claims["body_sha256"] != body_hash:
                raise InvalidAssertion("request body mismatch")
        except (InvalidAssertion, jwt.InvalidTokenError, ValueError, TypeError, KeyError, UnicodeError):
            raise HTTPException(401, "Invalid service assertion") from None
        digest = hashlib.sha256((self.issuer + "\0" + jti).encode("utf-8")).hexdigest()
        try:
            with sqlite3.connect(self.db_path, timeout=10, isolation_level=None) as conn:
                conn.execute("BEGIN IMMEDIATE")
                if int(time.time()) >= claims["exp"]:
                    conn.rollback()
                    raise HTTPException(401, "Invalid service assertion")
                conn.execute("DELETE FROM assertion_replay WHERE expires_at <= ?", (int(time.time()),))
                conn.execute("INSERT INTO assertion_replay(jti_digest,expires_at) VALUES (?,?)", (digest, claims["exp"]))
                conn.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(401, "Invalid service assertion") from None
        except sqlite3.Error:
            raise HTTPException(503, "Assertion replay store unavailable") from None
        return subject
