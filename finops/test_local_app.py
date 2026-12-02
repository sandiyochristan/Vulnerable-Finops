"""Smoke-test the single-process local UI and backend with a disposable database."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient


class LocalAppTests(unittest.TestCase):
    def test_frontend_and_payment_api(self):
        with tempfile.TemporaryDirectory() as directory:
            os.environ["FINOPS_DB_PATH"] = str(Path(directory) / "demo.db")
            os.environ["FINOPS_AUTH_MODE"] = "demo"
            os.environ.pop("FINOPS_LAB_ALLOW_STALE_APPROVALS", None)
            spec = importlib.util.spec_from_file_location("finops_local", Path(__file__).with_name("local_app.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            with TestClient(module.app) as client:
                page = client.get("/")
                self.assertEqual(page.status_code, 200)
                self.assertIn("<html", page.text.lower())
                self.assertEqual(client.get("/app.js").status_code, 200)
                self.assertFalse(client.get("/api/health").json()["lab_stale_approvals"])
                response = client.post("/api/payments", headers={"X-User": "alice"}, json={
                    "beneficiary": "Synthetic supplier", "amount_cents": 12500, "currency": "USD"})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["status"], "draft")


if __name__ == "__main__":
    unittest.main()
