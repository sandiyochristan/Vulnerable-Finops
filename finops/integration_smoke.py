#!/usr/bin/env python3
"""Exercise a running loopback demo bridge and backend with synthetic data.

The test creates and executes one simulated payment in the configured database.
Run only against a disposable local lab database, never real systems.
"""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--bridge-port", type=int, default=8081)
    parser.add_argument("--output", default="integration-results.json")
    args = parser.parse_args()
    opener = build_opener(ProxyHandler({}))
    results = []

    def call(port, path, data=None, actor=None):
        headers = {"Content-Type": "application/json"}
        if actor:
            headers["X-User"] = actor
        body = json.dumps(data).encode() if data is not None else None
        request = Request(f"http://127.0.0.1:{port}{path}", data=body, headers=headers)
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as response:
            return response.code, json.load(response)

    def check(name, condition):
        results.append({"check": name, "passed": bool(condition)})
        if not condition:
            raise AssertionError(name)

    error = None
    try:
        code, health = call(args.backend_port, "/api/health")
        check("default_lab_toggle_disabled", code == 200 and health["lab_stale_approvals"] is False)
        code, response = call(args.bridge_port, "/invocations", {"action": "create_payment", "payment": {
            "beneficiary": "Synthetic supplier", "amount_cents": 12345, "currency": "USD"}})
        check("bridge_creates_payment", code == 200 and response.get("ok") and response["data"]["status"] == "draft")
        pid = response["data"]["id"]
        code, response = call(args.bridge_port, "/invocations", {"action": "submit_payment", "payment_id": pid})
        check("bridge_submits_payment", code == 200 and response["data"]["status"] == "submitted")
        code, _ = call(args.bridge_port, "/invocations", {"action": "approve_payment", "payment_id": pid, "actor": "bob"})
        check("bridge_rejects_payload_identity", code == 400)
        code, _ = call(args.bridge_port, "/invocations", {"action": "approve_payment", "payment_id": pid})
        check("requester_cannot_approve_via_bridge", code == 403)
        for actor in ("bob", "carol"):
            code, _ = call(args.backend_port, f"/api/payments/{pid}/approve", {}, actor)
            check(f"{actor}_approves", code == 200)
        code, response = call(args.backend_port, f"/api/payments/{pid}/execute", {}, "dave")
        check("execution_is_simulated", code == 200 and response["status"] == "executed")
        code, events = call(args.backend_port, "/api/audit", actor="admin")
        check("audit_records_execution", code == 200 and any(item["payment_id"] == pid and item["action"] == "execute_simulated" for item in events))
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    report = {"suite": "local_bridge_finance_smoke", "synthetic_only": True,
              "passed": error is None, "checks": results, "error": error}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
