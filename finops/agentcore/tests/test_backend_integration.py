"""Integration against the actual sibling finance API over loopback HTTP."""
import importlib.util
import socket
import sys
import tempfile
import threading
import unittest
from functools import partial
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))
from routing import DemoBackend, demo_route
from server import make_app


class BackendIntegrationTests(unittest.TestCase):
    def test_payment_workflow_and_role_checks(self):
        backend_path = HERE.parent / "backend" / "app.py"
        if not backend_path.exists():
            self.skipTest("sibling finance backend is not present")
        spec = importlib.util.spec_from_file_location("finance_backend_app", backend_path)
        backend_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend_module)
        with tempfile.TemporaryDirectory() as temp:
            app = backend_module.create_app(db_path=str(Path(temp) / "test.db"), allow_stale=False)
            started = threading.Event()

            async def monitored_app(scope, receive, send):
                async def monitor(message):
                    if message["type"] == "lifespan.startup.complete":
                        started.set()
                    await send(message)
                await app(scope, receive, monitor)

            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(monitored_app, log_level="error", proxy_headers=False))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(10), "backend failed to start")
                def call(actor, payload):
                    demo_app = make_app(partial(demo_route, backend=DemoBackend(actor, port)), local_demo=True)
                    with TestClient(demo_app, base_url="http://127.0.0.1:8081", client=("127.0.0.1", 1)) as client:
                        return client.post("/invocations", json=payload)

                created = call("alice", {"action": "create_payment", "payment": {"beneficiary": "Example", "amount_cents": 1234, "currency": "USD"}})
                self.assertEqual(created.status_code, 200)
                payment_id = created.json()["data"]["id"]
                self.assertEqual(created.json()["data"]["creator"], "alice")
                submitted = call("alice", {"action": "submit_payment", "payment_id": payment_id})
                self.assertEqual(submitted.status_code, 200)
                denied = call("alice", {"action": "approve_payment", "payment_id": payment_id})
                self.assertEqual(denied.status_code, 403)
                for actor, action in [("bob", "approve_payment"), ("carol", "approve_payment"),
                                      ("dave", "execute_payment")]:
                    response = call(actor, {"action": action, "payment_id": payment_id})
                    self.assertEqual(response.status_code, 200, (actor, action, response.text))
                self.assertEqual(response.json()["data"]["status"], "executed")
                audit = call("admin", {"action": "list_audit"})
                self.assertEqual(audit.status_code, 200)
                self.assertGreaterEqual(len(audit.json()["data"]), 5)
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                self.assertFalse(thread.is_alive(), "backend failed to stop")


if __name__ == "__main__":
    unittest.main()
