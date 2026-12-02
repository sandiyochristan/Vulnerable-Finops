"""A deterministic, explicitly scoped finance tool router.

Payloads carry only tool arguments. They never establish an identity.
"""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ACTIONS = {
    "list_payments", "get_payment", "create_payment", "update_payment",
    "submit_payment", "approve_payment", "execute_payment", "list_audit",
}
PAYMENT_FIELDS = {"beneficiary", "amount_cents", "currency", "memo"}


class InvalidPayload(ValueError):
    pass


class BackendFailure(Exception):
    def __init__(self, status: int | None = None):
        self.status = status


def validate_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise InvalidPayload("Payload must be a JSON object")
    action = payload.get("action")
    if not isinstance(action, str) or action not in ACTIONS | {"capabilities"}:
        raise InvalidPayload("Unknown or missing action")
    expected = {"action"}
    if action in {"get_payment", "update_payment", "submit_payment", "approve_payment", "execute_payment"}:
        expected.add("payment_id")
    if action in {"create_payment", "update_payment"}:
        expected.add("payment")
    if set(payload) != expected:
        raise InvalidPayload("Unexpected or missing fields")
    if "payment_id" in payload and (type(payload["payment_id"]) is not int or not 1 <= payload["payment_id"] <= 2**63 - 1):
        raise InvalidPayload("payment_id must be a positive integer")
    if "payment" in payload:
        payment = payload["payment"]
        if not isinstance(payment, dict) or not payment or not set(payment) <= PAYMENT_FIELDS:
            raise InvalidPayload("Invalid payment fields")
        if action == "create_payment" and not {"beneficiary", "amount_cents", "currency"} <= set(payment):
            raise InvalidPayload("Missing required payment fields")
        for key, value in payment.items():
            if key == "amount_cents":
                if type(value) is not int or not 0 < value <= 2**63 - 1:
                    raise InvalidPayload("amount_cents must be a positive integer")
            elif not isinstance(value, str) or len(value) > 1000 or (key != "memo" and not value.strip()):
                raise InvalidPayload(f"Invalid {key}")
    return payload


def capabilities() -> dict:
    return {"ok": True, "mode": "runtime", "actions": sorted(ACTIONS),
            "backend_available": False,
            "message": "Tool execution is disabled until a verified identity and authenticated backend are implemented."}


def runtime_route(payload: object) -> tuple[int, dict]:
    try:
        request = validate_payload(payload)
    except InvalidPayload as exc:
        return 400, {"ok": False, "error": str(exc)}
    if request["action"] == "capabilities":
        return 200, capabilities()
    return 503, {"ok": False, "error": "backend_disabled", "mode": "runtime"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def payment_request(payload: dict) -> tuple[str, str, bytes]:
    """Build the exact method, path and bytes for a previously validated tool call."""
    action = payload["action"]
    path = "/api/audit" if action == "list_audit" else "/api/payments"
    if "payment_id" in payload:
        path += f"/{payload['payment_id']}"
    if action in {"submit_payment", "approve_payment", "execute_payment"}:
        path += "/" + action.removesuffix("_payment")
    method = {"create_payment": "POST", "update_payment": "PATCH",
              "submit_payment": "POST", "approve_payment": "POST", "execute_payment": "POST"}.get(action, "GET")
    body = json.dumps(payload["payment"]).encode() if "payment" in payload else b""
    return method, path, body


class DemoBackend:
    """Loopback-only client. Actor is fixed at server startup, not per request."""
    def __init__(self, actor: str, port: int = 8000):
        if actor not in {"alice", "bob", "carol", "dave", "admin"}:
            raise ValueError("Unknown demo actor")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid backend port")
        self.actor = actor
        self.base_url = f"http://127.0.0.1:{port}/api"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def execute(self, payload: dict) -> object:
        method, path, body = payment_request(payload)
        request = Request(self.base_url + path.removeprefix("/api"), data=body if method != "GET" else None, method=method,
                          headers={"X-User": self.actor, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(1_048_577)
                if len(raw) > 1_048_576:
                    raise BackendFailure()
                return json.loads(raw)
        except HTTPError as exc:
            raise BackendFailure(exc.code) from exc
        except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BackendFailure() from exc


def demo_route(payload: object, backend: DemoBackend) -> tuple[int, dict]:
    try:
        request = validate_payload(payload)
    except InvalidPayload as exc:
        return 400, {"ok": False, "error": str(exc)}
    if request["action"] == "capabilities":
        return 200, {"ok": True, "mode": "local_demo", "actions": sorted(ACTIONS),
                     "actor": backend.actor, "warning": "Synthetic actor; no authentication."}
    try:
        data = backend.execute(request)
    except BackendFailure as exc:
        status = exc.status if exc.status and 400 <= exc.status < 500 else 502
        return status, {"ok": False, "error": "backend_request_failed", "backend_status": exc.status}
    return 200, {"ok": True, "mode": "local_demo", "action": request["action"], "data": data}
