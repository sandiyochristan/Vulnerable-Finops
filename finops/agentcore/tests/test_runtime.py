import json
import sys
import threading
import unittest
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from main import app
from routing import DemoBackend, demo_route
from server import make_app


class FakeBackend(BaseHTTPRequestHandler):
    calls = []

    def handle_request(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode()
        self.calls.append((self.command, self.path, self.headers.get("X-User"), body))
        if self.path == "/api/payments/99":
            self.send_response(302)
            self.send_header("Location", "/api/audit")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"path": self.path}).encode())

    do_GET = handle_request
    do_POST = handle_request
    do_PATCH = handle_request

    def log_message(self, *args):
        pass


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = ThreadingHTTPServer(("127.0.0.1", 0), FakeBackend)
        cls.thread = threading.Thread(target=cls.backend.serve_forever, daemon=True)
        cls.thread.start()
        cls.demo = TestClient(make_app(partial(demo_route, backend=DemoBackend("alice", cls.backend.server_port)), local_demo=True),
                              base_url="http://127.0.0.1:8081", client=("127.0.0.1", 1234))
        cls.runtime = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.backend.shutdown()
        cls.thread.join()
        cls.backend.server_close()
        cls.demo.close()
        cls.runtime.close()

    def setUp(self):
        FakeBackend.calls.clear()

    def test_aws_health_capabilities_and_all_tools_fail_closed(self):
        self.assertEqual(self.runtime.get("/ping").json(), {"status": "Healthy"})
        capabilities = self.runtime.post("/invocations", json={"action": "capabilities"})
        self.assertEqual(capabilities.status_code, 200)
        self.assertFalse(capabilities.json()["backend_available"])
        cases = [
            {"action": "list_payments"}, {"action": "list_audit"},
            {"action": "get_payment", "payment_id": 1},
            {"action": "create_payment", "payment": {"beneficiary": "Demo", "amount_cents": 100, "currency": "USD"}},
            {"action": "update_payment", "payment_id": 1, "payment": {"memo": "demo"}},
        ] + [{"action": name + "_payment", "payment_id": 1} for name in ("submit", "approve", "execute")]
        for payload in cases:
            with self.subTest(payload=payload):
                response = self.runtime.post("/invocations", json=payload, headers={"X-User": "admin"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["error"], "backend_disabled")
        self.assertEqual(FakeBackend.calls, [])

    def test_payload_identity_is_rejected_in_both_modes(self):
        for client in [self.runtime, self.demo]:
            for field in ["actor", "user", "user_id", "identity", "headers"]:
                with self.subTest(field=field):
                    response = client.post("/invocations", json={"action": "list_payments", field: "admin"})
                    self.assertEqual(response.status_code, 400)
        self.assertEqual(FakeBackend.calls, [])

    def test_valid_routes_and_fixed_actor(self):
        cases = [
            ({"action": "list_payments"}, "GET", "/api/payments"),
            ({"action": "list_audit"}, "GET", "/api/audit"),
            ({"action": "get_payment", "payment_id": 7}, "GET", "/api/payments/7"),
            ({"action": "create_payment", "payment": {"beneficiary": "B", "amount_cents": 12, "currency": "USD"}}, "POST", "/api/payments"),
            ({"action": "update_payment", "payment_id": 7, "payment": {"memo": "x"}}, "PATCH", "/api/payments/7"),
        ] + [({"action": name + "_payment", "payment_id": 7}, "POST", "/api/payments/7/" + name) for name in ("submit", "approve", "execute")]
        for payload, method, path in cases:
            with self.subTest(path=path, method=method):
                response = self.demo.post("/invocations", json=payload, headers={"X-User": "admin"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(FakeBackend.calls[-1][:3], (method, path, "alice"))
                if "payment" in payload:
                    self.assertEqual(json.loads(FakeBackend.calls[-1][3]), payload["payment"])

    def test_validation_rejects_paths_bad_amounts_and_unexpected_fields(self):
        for payload in [
            {"action": "get_payment", "payment_id": "../audit"},
            {"action": "get_payment", "payment_id": True},
            {"action": "create_payment", "payment": {"beneficiary": "A", "amount_cents": 1.5, "currency": "USD"}},
            {"action": "create_payment", "payment": {"beneficiary": "A", "amount_cents": 1, "currency": "USD", "creator": "admin"}},
            {"action": "update_payment", "payment_id": 1, "payment": {}},
        ]:
            self.assertEqual(self.demo.post("/invocations", json=payload).status_code, 400)
        self.assertEqual(FakeBackend.calls, [])

    def test_local_only_and_http_input_guards(self):
        payload = {"action": "list_payments"}
        self.assertEqual(self.demo.post("/invocations", json=payload, headers={"Origin": "https://evil.test"}).status_code, 403)
        self.assertEqual(self.demo.post("/invocations", json=payload, headers={"Host": "evil.test"}).status_code, 403)
        remote = TestClient(make_app(partial(demo_route, backend=DemoBackend("alice", self.backend.server_port)), local_demo=True),
                            base_url="http://127.0.0.1:8081", client=("192.0.2.1", 1))
        self.assertEqual(remote.post("/invocations", json=payload).status_code, 403)
        self.assertEqual(self.demo.post("/invocations", content="{}", headers={"Content-Type": "text/plain"}).status_code, 415)
        self.assertEqual(self.demo.post("/invocations", content="{" , headers={"Content-Type": "application/json"}).status_code, 400)
        self.assertEqual(self.demo.post("/invocations", content=" " * 16385, headers={"Content-Type": "application/json"}).status_code, 413)
        self.assertEqual(FakeBackend.calls, [])
        remote.close()

    def test_backend_redirect_is_not_followed(self):
        response = self.demo.post("/invocations", json={"action": "get_payment", "payment_id": 99})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(len(FakeBackend.calls), 1)
        self.assertEqual(FakeBackend.calls[0][1], "/api/payments/99")


if __name__ == "__main__":
    unittest.main()
