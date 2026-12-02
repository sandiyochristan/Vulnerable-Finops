from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
import secrets
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
import jwt
import pytest

from app import create_app
from assertion_auth import AssertionConfig


@pytest.fixture(scope="module")
def signing_keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048), rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_pem(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@pytest.fixture
def auth_context(tmp_path, signing_keys):
    key, other = signing_keys
    config = AssertionConfig("runtime.example", "finance.example", {"key1": public_pem(key)})
    db = tmp_path / "auth.db"
    with TestClient(create_app(db, auth_mode="assertion", assertion_config=config)) as client:
        yield client, key, other, config, db


def claims(method="GET", path="/api/users", content=b"", subject="alice"):
    timestamp = int(time.time())
    return {"iss": "runtime.example", "aud": "finance.example", "sub": subject,
            "iat": timestamp, "nbf": timestamp, "exp": timestamp + 60,
            "jti": secrets.token_urlsafe(24), "htm": method, "htu": path,
            "body_sha256": hashlib.sha256(content).hexdigest()}


def auth(key, payload, kid="key1", **extra):
    return {"Authorization": "Bearer " + jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid, **extra})}


def test_valid_and_legacy_header_rejected(auth_context):
    client, key, _, _, _ = auth_context
    assert client.get("/api/health").json()["auth_mode"] == "assertion"
    assert client.get("/api/users", headers={"X-User": "alice"}).status_code == 401
    token_headers = auth(key, claims())
    assert client.get("/api/users", headers=token_headers).status_code == 200
    token_headers = auth(key, claims())
    token_headers["X-User"] = "admin"
    assert client.get("/api/users", headers=token_headers).status_code == 401


def test_assertion_authorizes_using_server_role(auth_context):
    client, key, _, _, _ = auth_context
    path = "/api/payments"
    body = json.dumps({"beneficiary": "Vendor", "amount_cents": 120, "currency": "USD"}, separators=(",", ":")).encode()
    requester = claims("POST", path, body)
    requester["roles"] = ["admin"]
    response = client.post(path, headers={**auth(key, requester), "Content-Type": "application/json"}, content=body)
    assert response.status_code == 201
    admin_path = "/api/audit"
    assert client.get(admin_path, headers=auth(key, claims(path=admin_path))).status_code == 403
    assert client.get(admin_path, headers=auth(key, claims(path=admin_path, subject="admin"))).status_code == 200


@pytest.mark.parametrize("fault", ["wrong_signature", "kid", "issuer", "audience", "subject", "expired", "future", "long_lived", "noninteger_time", "method", "path", "body", "jti", "remote_key"])
def test_rejects_invalid_assertions(auth_context, fault):
    client, key, other, _, _ = auth_context
    data = claims()
    options = {}
    if fault == "wrong_signature": key = other
    if fault == "kid": options["kid"] = "unknown"
    if fault == "issuer": data["iss"] = "untrusted"
    if fault == "audience": data["aud"] = "untrusted"
    if fault == "subject": data["sub"] = "unknown"
    if fault == "expired": data["exp"] = data["iat"] - 1
    if fault == "future": data["nbf"] = data["iat"] + 30
    if fault == "long_lived": data["exp"] = data["iat"] + 61
    if fault == "noninteger_time": data["iat"] = str(data["iat"])
    if fault == "method": data["htm"] = "POST"
    if fault == "path": data["htu"] = "/api/audit"
    if fault == "body": data["body_sha256"] = hashlib.sha256(b"other").hexdigest()
    if fault == "jti": data["jti"] = "short"
    if fault == "remote_key": options["jku"] = "https://attacker.invalid/jwks"
    assert client.get("/api/users", headers=auth(key, data, **options)).status_code == 401


def test_rejects_query_and_encoded_paths(auth_context):
    client, key, _, _, _ = auth_context
    assert client.get("/api/users?unused=1", headers=auth(key, claims())).status_code == 401
    assert client.get("/api/%75sers", headers=auth(key, claims())).status_code == 401


def test_duplicate_claims_rejected(auth_context):
    client, key, _, _, _ = auth_context
    header = b'{"alg":"RS256","kid":"key1","typ":"JWT"}'
    original = json.dumps(claims(), separators=(",", ":")).encode()
    payload = original[:-1] + b',"sub":"alice"}'
    b64 = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=")
    signing_input = b64(header) + b"." + b64(payload)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    token = (signing_input + b"." + b64(signature)).decode()
    assert client.get("/api/users", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_replay_atomic_and_persistent(auth_context):
    client, key, _, config, db = auth_context
    token = auth(key, claims())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.get("/api/users", headers=token).status_code, range(2)))
    assert sorted(results) == [200, 401]
    with TestClient(create_app(db, auth_mode="assertion", assertion_config=config)) as restarted:
        assert restarted.get("/api/users", headers=token).status_code == 401


def test_ap_workflow_uses_assertion_auth(auth_context):
    client, key, _, _, _ = auth_context

    def post(path, subject, body=None):
        content = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
        request_headers = {**auth(key, claims("POST", path, content, subject)), "Content-Type": "application/json"}
        return client.post(path, headers=request_headers, content=content)

    vendor = post("/api/vendors", "alice", {"name": "Supplier", "vendor_code": "S-1"})
    assert vendor.status_code == 201
    vendor_id = vendor.json()["id"]
    assert post(f"/api/vendors/{vendor_id}/approve", "bob").status_code == 200
    order = post("/api/purchase-orders", "alice", {"vendor_id": vendor_id, "po_number": "PO-1", "amount_cents": 500, "currency": "USD"})
    assert order.status_code == 201
    po_id = order.json()["id"]
    assert post(f"/api/purchase-orders/{po_id}/submit", "alice").status_code == 200
    assert post(f"/api/purchase-orders/{po_id}/approve", "bob").status_code == 200
    invoice = post("/api/invoices", "alice", {"vendor": "Supplier", "invoice_number": "I-1", "amount_cents": 500, "currency": "USD", "vendor_id": vendor_id, "po_id": po_id})
    assert invoice.status_code == 201
    invoice_id = invoice.json()["id"]
    assert post(f"/api/invoices/{invoice_id}/submit", "alice").status_code == 200
    assert post(f"/api/invoices/{invoice_id}/approve", "bob").status_code == 200
    assert post(f"/api/vendors/{vendor_id}/approve", "alice").status_code == 403


def test_replayed_mutation_has_one_effect(auth_context):
    client, key, _, _, _ = auth_context
    path = "/api/invoices"
    body = json.dumps({"vendor": "Vendor", "invoice_number": "INV-1", "amount_cents": 100, "currency": "USD"}, separators=(",", ":")).encode()
    token = {**auth(key, claims("POST", path, body)), "Content-Type": "application/json"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(path, headers=token, content=body).status_code, range(2)))
    assert sorted(results) == [201, 401]
    response = client.get(path, headers=auth(key, claims(path=path)))
    assert response.status_code == 200 and len(response.json()) == 1


def test_unavailable_replay_table_fails_closed(auth_context):
    client, key, _, _, db = auth_context
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE assertion_replay")
    assert client.get("/api/users", headers=auth(key, claims())).status_code == 503


def test_assertion_environment_configuration(tmp_path, signing_keys, monkeypatch):
    key, _ = signing_keys
    path = tmp_path / "public-keys.json"
    path.write_text(json.dumps({"key1": public_pem(key)}), encoding="utf-8")
    monkeypatch.setenv("FINOPS_AUTH_MODE", "assertion")
    monkeypatch.setenv("FINOPS_ASSERTION_ISSUER", "runtime.example")
    monkeypatch.setenv("FINOPS_ASSERTION_AUDIENCE", "finance.example")
    monkeypatch.setenv("FINOPS_ASSERTION_KEYS_FILE", str(path))
    with TestClient(create_app(tmp_path / "env.db")) as client:
        assert client.get("/api/users", headers=auth(key, claims())).status_code == 200


def test_configuration_fails_closed(tmp_path, signing_keys, monkeypatch):
    key, _ = signing_keys
    for name in ("FINOPS_ASSERTION_ISSUER", "FINOPS_ASSERTION_AUDIENCE", "FINOPS_ASSERTION_KEYS_FILE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        create_app(tmp_path / "x.db", auth_mode="assertion")
    with pytest.raises(ValueError):
        create_app(tmp_path / "x.db", auth_mode="other")
    config = AssertionConfig("runtime", "finance", {"k": public_pem(key)})
    with pytest.raises(ValueError):
        create_app(tmp_path / "x.db", allow_stale=True, auth_mode="assertion", assertion_config=config)
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    with pytest.raises(ValueError):
        create_app(tmp_path / "x.db", auth_mode="assertion", assertion_config=AssertionConfig("runtime", "finance", {"k": public_pem(weak)}))
