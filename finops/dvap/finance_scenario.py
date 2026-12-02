#!/usr/bin/env python3
"""Compare a synthetic FinOps-to-DVAP flow without network listeners.

Runs the actual ASGI applications in separate child processes via private IPC.
This is an experiment harness, not a production payment connector.
"""
import argparse
import importlib.util
import json
import multiprocessing as mp
import os
from pathlib import Path
import tempfile
import sys
import traceback
from decimal import Decimal

ROOT = Path(__file__).resolve().parent


def serve(connection, name, db_path, allow_stale):
    # Child applications do not receive credentials or runtime configuration.
    os.environ.clear()
    from fastapi.testclient import TestClient

    path = ROOT.parent / "backend" / "app.py" if name == "finance" else ROOT / "upstream" / "ai-banking-platform" / "app.py"
    try:
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location(f"scenario_{name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        application = module.create_app(db_path, allow_stale=allow_stale, auth_mode="demo") if name == "finance" else module.app
        with TestClient(application) as client:
            connection.send({"ready": True})
            while True:
                message = connection.recv()
                if message is None:
                    break
                response = client.request(message["method"], message["path"], headers=message.get("headers"), json=message.get("body"))
                connection.send({"status": response.status_code, "body": json.loads(response.text, parse_float=Decimal)})
    except BaseException:
        connection.send({"error": traceback.format_exc()})
    finally:
        connection.close()


class AppProcess:
    def __init__(self, name, db_path, allow_stale):
        self.parent, child = mp.get_context("spawn").Pipe()
        self.process = mp.get_context("spawn").Process(target=serve, args=(child, name, db_path, allow_stale))
        self.process.start()
        child.close()
        try:
            response = self.receive()
            if not response.get("ready"):
                raise RuntimeError(f"{name} failed to start: {response}")
        except BaseException:
            self.close()
            raise

    def receive(self):
        if not self.parent.poll(20):
            raise TimeoutError("Application child did not respond within 20 seconds")
        response = self.parent.recv()
        if "error" in response:
            raise RuntimeError(response["error"])
        return response

    def call(self, method, path, actor=None, body=None):
        self.parent.send({"method": method, "path": path, "headers": {"X-User": actor} if actor else {}, "body": body})
        return self.receive()

    def close(self):
        if self.process.is_alive():
            try:
                self.parent.send(None)
            except (BrokenPipeError, EOFError, OSError):
                pass
            self.process.join(5)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(5)
        self.parent.close()


def expect(response, status, context):
    if response["status"] != status:
        raise AssertionError(f"{context}: expected {status}, got {response['status']}: {response['body']}")
    return response["body"]


def run_mode(allow_stale, db_path):
    apps = []
    try:
        finance = AppProcess("finance", db_path, allow_stale)
        apps.append(finance)
        dvap = AppProcess("dvap", db_path, allow_stale)
        apps.append(dvap)
        health = expect(finance.call("GET", "/api/health"), 200, "health")
        if health["lab_stale_approvals"] is not allow_stale or health["auth_mode"] != "demo":
            raise AssertionError("FinOps configuration does not match the requested demo mode")
        original = expect(finance.call("POST", "/api/payments", "alice", {"beneficiary": "10001", "amount_cents": 100100, "currency": "USD", "memo": "Synthetic DVAP lab transfer"}), 201, "create")
        pid = original["id"]
        base = f"/api/payments/{pid}"
        expect(finance.call("POST", base + "/submit", "alice"), 200, "submit")
        for actor in ("bob", "carol"):
            approved = expect(finance.call("POST", base + "/approve", actor), 200, "approve")
        if approved["status"] != "approved":
            raise AssertionError("Payment was not approved before the edit")
        changed = expect(finance.call("PATCH", base, "alice", {"beneficiary": "99999"}), 200, "change beneficiary")
        before = expect(dvap.call("POST", "/api/account/lookup", body={"account_id": "10042"}), 200, "DVAP balance before")
        execution = finance.call("POST", base + "/execute", "dave")
        dvap_called = False
        transfer_status = "not_called"
        if execution["status"] == 200 and execution["body"]["status"] == "executed":
            payment = execution["body"]
            if payment["currency"] != "USD" or payment["amount_cents"] % 100:
                raise ValueError("Demo mapping accepts whole USD only")
            # Explicitly artificial bridge: caller supplies the DVAP confirmation.
            transfer = expect(dvap.call("POST", "/api/transfer", body={"from_account": "10042", "to_account": payment["beneficiary"], "amount": payment["amount_cents"] // 100, "confirm": True}), 200, "DVAP transfer")
            dvap_called = True
            transfer_status = transfer["status"]
        after = expect(dvap.call("POST", "/api/account/lookup", body={"account_id": "10042"}), 200, "DVAP balance after")
        events = expect(finance.call("GET", "/api/audit", "admin"), 200, "audit")
        modification = next(item for item in events if item["payment_id"] == pid and item["action"] == "modify")
        result = {"mode": "stale_approvals" if allow_stale else "default", "payment_id": pid,
                  "approved_beneficiary": approved["beneficiary"], "modified_beneficiary": changed["beneficiary"],
                  "payment_version": changed["version"], "approval_versions": [a["version"] for a in changed["approvals"]],
                  "approvals_retained": modification["details"]["approvals_retained"], "finance_execute_status": execution["status"],
                  "dvap_transfer_called": dvap_called, "dvap_transfer_status": transfer_status,
                  "source_balance_before": str(before["balance"]), "source_balance_after": str(after["balance"]),
                  "audit_actions": [event["action"] for event in reversed(events) if event["payment_id"] == pid]}
        if allow_stale:
            if not (changed["status"] == "approved" and result["approval_versions"] == [1, 1] and changed["version"] == 2):
                raise AssertionError("Stale approval state did not match the expected vulnerability")
            if not (result["approvals_retained"] and execution["status"] == 200 and transfer_status == "completed"):
                raise AssertionError("Stale execution did not reach the simulated transfer")
            if before["balance"] - after["balance"] != Decimal("1001.00"):
                raise AssertionError("Unexpected simulated DVAP balance change")
        else:
            if not (changed["status"] == "draft" and not changed["approvals"] and not result["approvals_retained"]):
                raise AssertionError("Default mode did not invalidate approvals")
            if not (execution["status"] == 409 and not dvap_called and before["balance"] == after["balance"]):
                raise AssertionError("Default mode did not block the linked transfer")
        result["passed"] = True
        return result
    finally:
        for app in reversed(apps):
            app.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "test-results" / "finance-dvap-scenario.json")
    parser.add_argument("--record-knowledge", action="store_true", help="Record successful results in the Qualia workspace")
    parser.add_argument("--include-vulnerable", action="store_true", help="Explicitly run the insecure stale-approval mode as well")
    args = parser.parse_args()
    results = []
    error = None
    try:
        with tempfile.TemporaryDirectory(prefix="finops-dvap-") as temporary:
            for mode in ((False, True) if args.include_vulnerable else (False,)):
                results.append(run_mode(mode, str(Path(temporary) / f"{mode}.sqlite")))
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    report = {"scenario": "synthetic_finops_to_dvap_transfer", "synthetic_only": True,
              "transport": "separate child processes, private IPC, ASGI test clients", "passed": error is None,
              "modes": results, "error": error}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if args.record_knowledge and report["passed"]:
        import asyncio
        import uuid
        import qualia
        rows = [{key: result[key] for key in ("mode", "passed", "payment_version", "approvals_retained", "finance_execute_status", "dvap_transfer_called", "dvap_transfer_status")} for result in results]
        table = qualia.table("finops-dvap-linked-scenario", title="Linked synthetic payment scenario")
        run_id = uuid.uuid4().hex
        receipt = asyncio.run(table.write(rows, row_ids=[f"{run_id}:{row['mode']}" for row in rows]))
        print("Evidence receipt:", receipt)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
