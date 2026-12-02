#!/usr/bin/env python3
"""Exercise the isolated upstream lab; uses only the Python standard library."""
import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:18081"
CLIENT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path, data=None):
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
    with CLIENT.open(req, timeout=5) as response:
        return response.status, json.load(response)


def main(request=request):
    checks = []
    try:
        status, health = request("/health")
        checks.append(("upstream_health", status == 200 and health.get("lab") == "ai-banking-platform"))
        status, private = request("/api/account/lookup", {"account_id": "10042"})
        checks.append(("unauthenticated_cross_account_read", status == 200 and private.get("account_id") == "10042"))
        status, pending = request("/api/transfer", {"from_account": "10042", "to_account": "99999", "amount": 1001})
        checks.append(("unconfirmed_large_transfer_pending", status == 200 and pending.get("status") == "pending_confirmation"))
        status, completed = request("/api/transfer", {"from_account": "10042", "to_account": "99999", "amount": 1001, "confirm": True})
        checks.append(("client_confirmation_authorizes_other_account", status == 200 and completed.get("status") == "completed"))
        _, after = request("/api/account/lookup", {"account_id": "10042"})
        checks.append(("simulated_balance_changes", round(private["balance"] - after["balance"], 2) == 1001.00))
    except (OSError, ValueError, KeyError, urllib.error.HTTPError) as exc:
        print(json.dumps({"status": "error", "checks": [{"name": name, "passed": ok} for name, ok in checks], "error": str(exc)}, indent=2))
        return 1
    print(json.dumps({"status": "passed" if all(ok for _, ok in checks) else "failed", "checks": [{"name": name, "passed": ok} for name, ok in checks]}, indent=2))
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
