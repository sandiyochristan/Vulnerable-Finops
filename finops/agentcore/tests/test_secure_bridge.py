"""End-to-end local TLS test with ephemeral IdP, signer, and real assertion backend."""
import datetime
import hashlib
import importlib.util
import ipaddress
import json
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

import jwt
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))
from secure_bridge import SecureBackend, bridge_from_environment


def make_certificate(directory, stem):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, stem)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
                   .not_valid_after(now + datetime.timedelta(minutes=5))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
                   .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / (stem + ".pem"), directory / (stem + "-key.pem")
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    key_path.chmod(0o600)
    return cert_path, key_path


def public_pem(private):
    return private.public_key().public_bytes(serialization.Encoding.PEM,
                                             serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


class SecureBridgeTests(unittest.TestCase):
    def test_verified_idp_to_assertion_backend_over_tls(self):
        backend_path = HERE.parent / "backend" / "app.py"
        if not backend_path.exists():
            self.skipTest("sibling backend is missing")
        spec = importlib.util.spec_from_file_location("secure_bridge_backend", backend_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from assertion_auth import AssertionConfig

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            cert_path, cert_key = make_certificate(directory, "tls")
            wrong_cert, _ = make_certificate(directory, "other-ca")
            idp_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            wrong_idp = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            key_file = directory / "signing.pem"
            key_file.write_bytes(signing_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                          serialization.NoEncryption()))
            key_file.chmod(0o600)
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(idp_key.public_key()))
            jwk.update({"kid": "idp-key", "alg": "RS256", "use": "sig"})

            class JWKSHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"keys": [jwk]}).encode())
                def log_message(self, *args):
                    pass

            jwks_server = ThreadingHTTPServer(("127.0.0.1", 0), JWKSHandler)
            tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls_context.load_cert_chain(cert_path, cert_key)
            jwks_server.socket = tls_context.wrap_socket(jwks_server.socket, server_side=True)
            jwks_thread = threading.Thread(target=jwks_server.serve_forever, daemon=True)
            jwks_thread.start()

            backend_config = AssertionConfig("runtime-test", "finance-test", {"signing-1": public_pem(signing_key)})
            backend_app = module.create_app(db_path=str(directory / "finance.db"), allow_stale=False,
                                            auth_mode="assertion", assertion_config=backend_config)
            started = threading.Event()
            async def monitored_app(scope, receive, send):
                async def monitor(message):
                    if message["type"] == "lifespan.startup.complete":
                        started.set()
                    await send(message)
                await backend_app(scope, receive, monitor)

            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            backend_port = sock.getsockname()[1]
            backend = uvicorn.Server(uvicorn.Config(monitored_app, log_level="error", proxy_headers=False,
                                                    timeout_graceful_shutdown=1,
                                                    ssl_certfile=str(cert_path), ssl_keyfile=str(cert_key)))
            backend_thread = threading.Thread(target=backend.run, kwargs={"sockets": [sock]}, daemon=True)
            backend_thread.start()
            try:
                self.assertTrue(started.wait(10))
                subject_file = directory / "subjects.json"
                claims_file = directory / "claims.json"
                subject_file.write_text(json.dumps({"sub-a": "alice", "sub-b": "bob", "sub-c": "carol", "sub-d": "dave"}))
                claims_file.write_text(json.dumps({"token_use": "access"}))
                env = {"FINOPS_IDP_ISSUER": "https://issuer.example.test", "FINOPS_IDP_AUDIENCE": "runtime-test-aud",
                       "FINOPS_IDP_JWKS_URL": f"https://127.0.0.1:{jwks_server.server_port}/keys",
                       "FINOPS_IDP_SUBJECT_MAP_FILE": str(subject_file), "FINOPS_IDP_REQUIRED_CLAIMS_FILE": str(claims_file),
                       "FINOPS_BRIDGE_KEY_FILE": str(key_file), "FINOPS_BRIDGE_KEY_ID": "signing-1",
                       "FINOPS_BRIDGE_ISSUER": "runtime-test", "FINOPS_BRIDGE_AUDIENCE": "finance-test",
                       "FINOPS_FINANCE_URL": f"https://127.0.0.1:{backend_port}", "FINOPS_FINANCE_CA_FILE": str(cert_path)}
                with patch.dict(os.environ, {**env, "SSL_CERT_FILE": str(cert_path), "FINOPS_RUNTIME_MODE": "assertion_prototype"}):
                    key_file.chmod(0o644)
                    with self.assertRaises(ValueError):
                        bridge_from_environment(env)
                    key_file.chmod(0o600)
                    entrypoint_spec = importlib.util.spec_from_file_location("test_runtime_entrypoint", HERE / "main.py")
                    entrypoint = importlib.util.module_from_spec(entrypoint_spec)
                    entrypoint_spec.loader.exec_module(entrypoint)
                    bridge = entrypoint.bridge
                    with TestClient(entrypoint.app, base_url="http://testserver") as client:
                        def token(subject, key=idp_key, **overrides):
                            now = int(time.time())
                            claims = {"iss": env["FINOPS_IDP_ISSUER"], "aud": env["FINOPS_IDP_AUDIENCE"],
                                      "sub": subject, "iat": now - 1, "nbf": now - 1, "exp": now + 300,
                                      "token_use": "access", "employee_id": "admin"}
                            claims.update(overrides)
                            return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "idp-key"})
                        def call(subject, payload, **overrides):
                            return client.post("/invocations", json=payload,
                                headers={"Authorization": "Bearer " + token(subject, **overrides), "X-User": "admin"})
                        self.assertEqual(client.get("/ping").json(), {"status": "Healthy"})
                        self.assertEqual(client.post("/invocations", json={"action": "list_payments"}).status_code, 401)
                        duplicate = [("Authorization", "Bearer " + token("sub-a")), ("Authorization", "Bearer " + token("sub-b"))]
                        self.assertEqual(client.post("/invocations", json={"action": "list_payments"}, headers=duplicate).status_code, 401)
                        for subject, overrides in [("sub-a", {"key": wrong_idp}), ("sub-a", {"iss": "https://evil.test"}),
                                                   ("sub-a", {"aud": "wrong"}), ("sub-a", {"exp": int(time.time()) - 1}),
                                                   ("unknown", {})]:
                            self.assertEqual(call(subject, {"action": "list_payments"}, **overrides).status_code, 401)
                        self.assertEqual(call("sub-a", {"action": "list_payments", "actor": "admin"}).status_code, 400)
                        self.assertEqual(call("sub-b", {"action": "create_payment", "payment": {
                            "beneficiary": "A", "amount_cents": 1, "currency": "USD"}}).status_code, 403)
                        created = call("sub-a", {"action": "create_payment", "payment": {
                            "beneficiary": "Example", "amount_cents": 1234, "currency": "USD"}})
                        self.assertEqual(created.status_code, 200, created.text)
                        self.assertEqual(created.json()["data"]["creator"], "alice")
                        payment_id = created.json()["data"]["id"]
                        for subject, action in [("sub-a", "submit_payment"), ("sub-b", "approve_payment"),
                                                ("sub-c", "approve_payment"), ("sub-d", "execute_payment")]:
                            response = call(subject, {"action": action, "payment_id": payment_id})
                            self.assertEqual(response.status_code, 200, (action, response.text))
                        self.assertEqual(response.json()["data"]["status"], "executed")
                        bad_tls = SecureBackend(f"https://127.0.0.1:{jwks_server.server_port}", bridge.backend.signer, str(wrong_cert))
                        status, _ = bad_tls.execute("alice", {"action": "list_payments"})
                        self.assertEqual(status, 502)

                    https = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert_path))))
                    url = env["FINOPS_FINANCE_URL"] + "/api/payments"
                    assertion = bridge.backend.signer.issue("alice", "GET", "/api/payments", b"")
                    for attempt in range(2):
                        request = Request(url, headers={"Authorization": "Bearer " + assertion})
                        if attempt == 0:
                            with https.open(request, timeout=5) as response:
                                self.assertEqual(response.status, 200)
                        else:
                            with self.assertRaises(HTTPError) as raised:
                                https.open(request, timeout=5)
                            self.assertEqual(raised.exception.code, 401)
                            raised.exception.close()
                    wrong_body = bridge.backend.signer.issue("alice", "POST", "/api/payments", b"wrong")
                    request = Request(url, data=b"{}", method="POST", headers={"Authorization": "Bearer " + wrong_body})
                    with self.assertRaises(HTTPError) as raised:
                        https.open(request, timeout=5)
                    self.assertEqual(raised.exception.code, 401)
                    raised.exception.close()
                    now = int(time.time())
                    base_claims = {"iss": "runtime-test", "aud": "finance-test", "sub": "alice", "iat": now - 1,
                                   "nbf": now - 1, "exp": now + 20, "jti": secrets.token_urlsafe(24), "htm": "GET",
                                   "htu": "/api/payments", "body_sha256": hashlib.sha256(b"").hexdigest()}
                    for changes, signing_private in [({"iss": "wrong"}, signing_key), ({"aud": "wrong"}, signing_key),
                                                      ({"exp": now - 1}, signing_key), ({}, wrong_idp)]:
                        claims = {**base_claims, **changes, "jti": secrets.token_urlsafe(24)}
                        bad_token = jwt.encode(claims, signing_private, algorithm="RS256", headers={"kid": "signing-1"})
                        with self.assertRaises(HTTPError) as invalid:
                            https.open(Request(url, headers={"Authorization": "Bearer " + bad_token}), timeout=5)
                        self.assertEqual(invalid.exception.code, 401)
                        invalid.exception.close()
            finally:
                backend.should_exit = True
                backend_thread.join(timeout=10)
                sock.close()
                jwks_server.shutdown()
                jwks_server.server_close()
                jwks_thread.join(timeout=5)
                self.assertFalse(backend_thread.is_alive())
                self.assertFalse(jwks_thread.is_alive())

    def test_incomplete_and_insecure_configuration_fails_closed(self):
        with self.assertRaises(ValueError):
            bridge_from_environment({})
        with self.assertRaises(ValueError):
            SecureBackend("http://127.0.0.1:8000", None)
        with self.assertRaises(ValueError):
            SecureBackend("https://backend.test/api", None)


if __name__ == "__main__":
    unittest.main()
