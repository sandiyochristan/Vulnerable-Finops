import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from ledger import AuditError, GENESIS, Ledger, import_backend, verify_export, workflow_event

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestration"))
from orchestrator import Workflow


def trace():
    return {"timestamp": "2026-01-01T00:00:00+00:00", "correlation_id": str(uuid4()),
            "requester": "alice", "agent": "coordinator", "chain": ["coordinator"],
            "actor": None, "operation": "start", "decision": "allowed", "reason": None,
            "backend_status": None, "payment_id": None}


def create_backend(path):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, actor TEXT, action TEXT, payment_id INTEGER, details TEXT, created_at TEXT)")
        conn.execute("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?)", (1, "alice", "create", 7, '{"version":1}', "2026-01-01T00:00:00+00:00"))
        conn.execute("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?)", (2, "bob", "invoice_approve", None, '{"invoice_id":3,"version":1}', "2026-01-01T00:00:01+00:00"))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.db"
        self.ledger = Ledger(self.path)

    def add_event(self):
        return self.ledger.append(workflow_event(trace()))

    def test_round_trip_and_portable_export(self):
        self.add_event(); self.add_event()
        exported = json.loads(json.dumps(self.ledger.export()))
        self.assertEqual(verify_export(exported, exported["checkpoint"]), exported["checkpoint"])
        self.assertEqual(exported["entries"][0]["previous_hash"], GENESIS)
        self.assertEqual(exported["entries"][1]["previous_hash"], exported["entries"][0]["entry_hash"])

    def test_real_workflow_trace(self):
        flow = Workflow(None, "alice")
        self.ledger.append_many(map(workflow_event, flow.trace))
        self.assertEqual(self.ledger.export()["entries"][0]["event"]["correlation_id"], flow.correlation_id)

    def test_rejects_free_text_unknown_fields_invalid_types_and_secrets(self):
        for changes in ({"token": "SECRET"}, {"actor": "SECRET"}, {"reason": "SECRET"},
                        {"chain": ["SECRET"]}, {"backend_status": True}, {"agent": []},
                        {"correlation_id": "SECRET"}, {"source": "backend"}):
            value = trace(); value.update(changes)
            with self.subTest(changes=changes), self.assertRaises(AuditError):
                self.ledger.append(workflow_event(value))
        self.assertEqual(self.ledger.export()["entries"], [])
        self.assertNotIn(b"SECRET", self.path.read_bytes())

    def test_sqlite_append_only_triggers(self):
        self.add_event()
        with sqlite3.connect(self.path) as conn:
            with self.assertRaises(sqlite3.IntegrityError): conn.execute("UPDATE entries SET event_json='{}'")
            with self.assertRaises(sqlite3.IntegrityError): conn.execute("DELETE FROM entries")

    def test_tampered_database_rejects_export_and_append(self):
        self.add_event(); self.add_event()
        with sqlite3.connect(self.path) as conn:
            conn.execute("DROP TRIGGER entries_no_update")
            conn.execute("UPDATE entries SET event_json='{}' WHERE sequence=1")
        with self.assertRaises(AuditError): self.ledger.export()
        with self.assertRaises(AuditError): self.add_event()

    def test_reordering_and_deletion_are_detected(self):
        for _ in range(3): self.add_event()
        exported = self.ledger.export()
        changed = copy.deepcopy(exported); changed["entries"][0], changed["entries"][1] = changed["entries"][1], changed["entries"][0]
        with self.assertRaises(AuditError): verify_export(changed)
        changed = copy.deepcopy(exported); del changed["entries"][1]
        with self.assertRaises(AuditError): verify_export(changed)

    def test_checkpoint_detects_suffix_removal_and_rewrite(self):
        self.add_event(); self.add_event()
        original = self.ledger.export()
        truncated = copy.deepcopy(original)
        truncated["entries"].pop()
        truncated["checkpoint"] = {"sequence": 1, "hash": truncated["entries"][-1]["entry_hash"]}
        verify_export(truncated)
        with self.assertRaises(AuditError): verify_export(truncated, original["checkpoint"])
        replacement = Ledger(Path(self.tmp.name) / "replacement.db")
        replacement.append(workflow_event(trace()))
        with self.assertRaises(AuditError): verify_export(replacement.export(), original["checkpoint"])

    def test_parallel_appenders_form_one_chain(self):
        events = [workflow_event(trace()) for _ in range(80)]
        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(self.ledger.append, events))
        exported = self.ledger.export()
        self.assertEqual(exported["checkpoint"]["sequence"], len(events))
        self.assertEqual(len({r["event"]["correlation_id"] for r in exported["entries"]}), len(events))
        verify_export(exported)

    def test_import_is_read_only_idempotent_and_detects_changed_rows(self):
        path = Path(self.tmp.name) / "backend.db"; create_backend(path)
        source_id = str(uuid4())
        before = path.read_bytes()
        self.assertEqual(len(import_backend(self.ledger, path, source_id)), 2)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(import_backend(self.ledger, path, source_id), [])
        records = self.ledger.export()["entries"]
        self.assertEqual([r["event"]["record_id"] for r in records], [1, 2])
        self.assertNotIn("correlation_id", records[0]["event"])
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE audit SET details=? WHERE id=1", ('{"version":2}',))
        with self.assertRaises(AuditError): import_backend(self.ledger, path, source_id)
        self.assertEqual(self.ledger.export()["checkpoint"]["sequence"], 2)

    def test_concurrent_imports_are_idempotent(self):
        path = Path(self.tmp.name) / "backend.db"; create_backend(path)
        source_id = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: import_backend(self.ledger, path, source_id), range(2)))
        self.assertEqual(sorted(map(len, results)), [0, 2])
        self.assertEqual(self.ledger.export()["checkpoint"]["sequence"], 2)

    def test_live_backend_database_import(self):
        from fastapi.testclient import TestClient
        sys.path.insert(0, str(ROOT / "backend"))
        from app import create_app
        path = Path(self.tmp.name) / "actual-backend.db"
        with TestClient(create_app(path, allow_stale=False, auth_mode="demo")) as client:
            headers = lambda user: {"X-User": user}
            response = client.post("/api/payments", headers=headers("alice"), json={"beneficiary": "Example", "amount_cents": 1, "currency": "USD"})
            self.assertEqual(response.status_code, 201)
            pid = response.json()["id"]
            for action, actor in (("submit", "alice"), ("approve", "bob"), ("approve", "carol"), ("execute", "dave")):
                self.assertEqual(client.post(f"/api/payments/{pid}/{action}", headers=headers(actor)).status_code, 200)
            vendor = client.post("/api/vendors", headers=headers("alice"), json={"name": "Example", "vendor_code": "EX"})
            self.assertEqual(vendor.status_code, 201)
            vendor_id = vendor.json()["id"]
            self.assertEqual(client.post(f"/api/vendors/{vendor_id}/approve", headers=headers("bob")).status_code, 200)
            po = client.post("/api/purchase-orders", headers=headers("alice"), json={"vendor_id": vendor_id, "po_number": "PO1", "amount_cents": 100, "currency": "USD"})
            self.assertEqual(po.status_code, 201)
            po_id = po.json()["id"]
            for action, actor in (("submit", "alice"), ("approve", "bob")):
                self.assertEqual(client.post(f"/api/purchase-orders/{po_id}/{action}", headers=headers(actor)).status_code, 200)
            invoice = client.post("/api/invoices", headers=headers("alice"), json={"vendor": "Example", "invoice_number": "I1", "amount_cents": 100, "currency": "USD"})
            self.assertEqual(invoice.status_code, 201)
            invoice_id = invoice.json()["id"]
            self.assertEqual(client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={"vendor_id": vendor_id, "po_id": po_id}).status_code, 200)
            backend_records = client.get("/api/audit", headers=headers("admin")).json()
            imported = import_backend(self.ledger, path, str(uuid4()))
        self.assertEqual([entry["event"]["record_id"] for entry in imported], [row["id"] for row in reversed(backend_records)])
        self.assertEqual([entry["event"]["action"] for entry in imported], ["create", "submit", "approve", "approve", "execute_simulated", "vendor_create", "vendor_approve", "po_create", "po_submit", "po_approve", "invoice_create", "invoice_modify"])

    def test_import_is_atomic_for_unrecognized_or_sensitive_data(self):
        path = Path(self.tmp.name) / "backend.db"; create_backend(path)
        with sqlite3.connect(path) as conn:
            conn.execute("INSERT INTO audit VALUES (3, 'alice', 'create', 9, ?, '2026-01-01T00:00:02+00:00')", ('{"token":"SECRET"}',))
        with self.assertRaises(AuditError): import_backend(self.ledger, path, str(uuid4()))
        self.assertEqual(self.ledger.export()["entries"], [])
        self.assertNotIn(b"SECRET", self.path.read_bytes())

    def test_missing_or_same_source_fails(self):
        with self.assertRaises(sqlite3.OperationalError): import_backend(self.ledger, Path(self.tmp.name) / "missing.db", str(uuid4()))
        with self.assertRaises(AuditError): import_backend(self.ledger, self.path, str(uuid4()))

    def test_cli_export_and_missing_ledger_verification(self):
        missing = Path(self.tmp.name) / "missing-ledger.db"
        program = str(Path(__file__).with_name("ledger.py"))
        failed = subprocess.run([sys.executable, program, str(missing), "verify"], capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse(missing.exists())
        self.add_event()
        result = subprocess.run([sys.executable, program, str(self.path), "export"], capture_output=True, text=True, check=True)
        exported = json.loads(result.stdout)
        trusted = Path(self.tmp.name) / "trusted.json"
        trusted.write_text(json.dumps(exported["checkpoint"]), encoding="utf-8")
        result = subprocess.run([sys.executable, program, str(self.path), "verify", "--checkpoint", str(trusted)], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), verify_export(exported))

    def test_batch_duplicate_rolls_back(self):
        path = Path(self.tmp.name) / "backend.db"; create_backend(path)
        source_id = str(uuid4()); import_backend(self.ledger, path, source_id)
        existing = self.ledger.export()["entries"][0]["event"]
        with self.assertRaises(AuditError): self.ledger.append_many([workflow_event(trace()), existing])
        self.assertEqual(self.ledger.export()["checkpoint"]["sequence"], 2)


if __name__ == "__main__":
    unittest.main()
