"""Deterministic, in-process orchestration for the synthetic local finance lab.

This module is not an authentication, isolation, or production authorization layer.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


class OrchestrationError(Exception):
    """A local policy, validation, or backend failure."""


class BackendError(OrchestrationError):
    def __init__(self, status: int | None = None):
        self.status = status
        super().__init__(f"Backend request failed (status={status})")


@dataclass(frozen=True)
class Agent:
    name: str
    tools: frozenset[str]
    delegates: frozenset[str]


AGENTS = {
    "coordinator": Agent("coordinator", frozenset({"create", "submit", "read"}),
                         frozenset({"request_agent", "review_agent"})),
    "request_agent": Agent("request_agent", frozenset({"create", "submit", "read"}),
                           frozenset({"payment_agent"})),
    "payment_agent": Agent("payment_agent", frozenset({"create", "submit", "read"}), frozenset()),
    "review_agent": Agent("review_agent", frozenset({"read"}), frozenset()),
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LoopbackBackend:
    """Fixed loopback destination; X-User is a forgeable synthetic lab identity."""
    def __init__(self, port: int = 8000):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid backend port")
        self.base_url = f"http://127.0.0.1:{port}/api/payments"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def call(self, actor: str, action: str, *, payment_id: int | None = None,
             payment: dict[str, Any] | None = None) -> dict[str, Any]:
        if action not in {"create", "read", "submit", "approve"}:
            raise ValueError("Unknown backend action")
        if action != "create" and (type(payment_id) is not int or not 1 <= payment_id <= 2**63 - 1):
            raise ValueError("Invalid payment ID")
        path = self.base_url if action == "create" else f"{self.base_url}/{payment_id}"
        if action in {"submit", "approve"}:
            path += f"/{action}"
        body = json.dumps(payment).encode() if action == "create" else None
        method = "GET" if action == "read" else "POST"
        request = Request(path, data=body, method=method,
                          headers={"X-User": actor, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(1_048_577)
                if len(raw) > 1_048_576:
                    raise BackendError()
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise BackendError()
                return data
        except HTTPError as exc:
            raise BackendError(exc.code) from exc
        except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BackendError() from exc


@dataclass(frozen=True)
class _Grant:
    agent: str
    tools: frozenset[str]
    chain: tuple[str, ...]


class Workflow:
    """One bounded payment workflow, with requester and grants held in process."""
    def __init__(self, backend: LoopbackBackend, requester: str, *, max_steps: int = 20, max_depth: int = 3):
        if requester != "alice":
            raise ValueError("Only synthetic requester alice is supported")
        if type(max_steps) is not int or not 1 <= max_steps <= 100:
            raise ValueError("max_steps must be an integer from 1 to 100")
        if type(max_depth) is not int or not 0 <= max_depth <= 8:
            raise ValueError("max_depth must be an integer from 0 to 8")
        self._backend = backend
        self._requester = requester
        self._max_steps = max_steps
        self._max_depth = max_depth
        self._steps = 0
        self._payment_id: int | None = None
        self._grants: dict[str, _Grant] = {}
        self._trace: list[dict[str, Any]] = []
        self.correlation_id = str(uuid4())
        self.root = self._grant(AGENTS["coordinator"].name, AGENTS["coordinator"].tools, ("coordinator",))
        self._event("start", "allowed", agent="coordinator", chain=("coordinator",))

    @property
    def requester(self) -> str:
        return self._requester

    @property
    def payment_id(self) -> int | None:
        return self._payment_id

    @property
    def trace(self) -> list[dict[str, Any]]:
        return [dict(event, chain=list(event["chain"])) for event in self._trace]

    def _event(self, operation: str, decision: str, *, agent: str | None = None,
               chain: tuple[str, ...] = (), actor: str | None = None,
               reason: str | None = None, status: int | None = None) -> None:
        self._trace.append({"timestamp": datetime.now(timezone.utc).isoformat(),
                            "correlation_id": self.correlation_id, "requester": self._requester,
                            "agent": agent, "chain": list(chain), "actor": actor,
                            "operation": operation, "decision": decision,
                            "reason": reason, "backend_status": status,
                            "payment_id": self._payment_id})

    def _consume(self, operation: str, grant: _Grant | None, actor: str | None = None) -> None:
        if self._steps >= self._max_steps:
            self._event(operation, "denied", agent=grant.agent if grant else None,
                        chain=grant.chain if grant else (), actor=actor, reason="step_limit")
            raise OrchestrationError("Workflow step limit reached")
        self._steps += 1

    def _grant(self, agent: str, tools: frozenset[str], chain: tuple[str, ...]) -> str:
        token = str(uuid4())
        self._grants[token] = _Grant(agent, tools, chain)
        return token

    def _resolve(self, token: str, operation: str) -> _Grant:
        grant = self._grants.get(token) if isinstance(token, str) else None
        self._consume(operation, grant)
        if grant is None:
            self._event(operation, "denied", reason="unknown_grant")
            raise OrchestrationError("Unknown grant")
        return grant

    def delegate(self, token: str, target: str, tools: set[str] | frozenset[str]) -> str:
        grant = self._resolve(token, "delegate")
        if (not isinstance(target, str) or target not in AGENTS or
                not isinstance(tools, (set, frozenset)) or not tools or
                not all(isinstance(tool, str) for tool in tools)):
            self._event("delegate", "denied", agent=grant.agent, chain=grant.chain, reason="invalid_request")
            raise OrchestrationError("Invalid delegation request")
        requested = frozenset(tools)
        if target not in AGENTS[grant.agent].delegates:
            reason = "delegation_edge"
        elif len(grant.chain) - 1 >= self._max_depth:
            reason = "depth_limit"
        elif not requested <= grant.tools or not requested <= AGENTS[target].tools:
            reason = "scope_widening"
        else:
            chain = grant.chain + (target,)
            child = self._grant(target, requested, chain)
            self._event("delegate", "allowed", agent=target, chain=chain)
            return child
        self._event("delegate", "denied", agent=grant.agent, chain=grant.chain, reason=reason)
        raise OrchestrationError(f"Delegation denied: {reason}")

    def call(self, token: str, action: str, *, payment: dict[str, Any] | None = None,
             payment_id: int | None = None) -> dict[str, Any]:
        trace_action = action if isinstance(action, str) and action in {"create", "read", "submit", "approve", "execute"} else "unknown_action"
        grant = self._resolve(token, trace_action)
        if not isinstance(action, str) or action not in grant.tools:
            self._event(trace_action, "denied", agent=grant.agent, chain=grant.chain, reason="tool_scope")
            raise OrchestrationError("Tool not granted")
        if action == "create":
            if (self._payment_id is not None or not isinstance(payment, dict) or payment_id is not None
                    or not {"beneficiary", "amount_cents", "currency"} <= payment.keys()
                    or not payment.keys() <= {"beneficiary", "amount_cents", "currency", "memo"}
                    or type(payment.get("amount_cents")) is not int
                    or any(not isinstance(payment[key], str) for key in payment if key != "amount_cents")):
                self._event(action, "denied", agent=grant.agent, chain=grant.chain, reason="invalid_create")
                raise OrchestrationError("Create requires an unbound workflow and payment")
        elif payment is not None or type(payment_id) is not int or payment_id != self._payment_id:
            self._event(action, "denied", agent=grant.agent, chain=grant.chain, reason="payment_scope")
            raise OrchestrationError("Payment is outside this workflow")
        self._event(action, "attempt", agent=grant.agent, chain=grant.chain, actor=self._requester)
        try:
            result = self._backend.call(self._requester, action, payment=payment, payment_id=payment_id)
        except BackendError as exc:
            self._event(action, "failed", agent=grant.agent, chain=grant.chain, actor=self._requester,
                        reason="backend_failure", status=exc.status)
            raise
        if action == "create":
            created_id = result.get("id")
            if type(created_id) is not int or not 1 <= created_id <= 2**63 - 1:
                self._event(action, "failed", agent=grant.agent, chain=grant.chain, actor=self._requester,
                            reason="invalid_backend_response")
                raise OrchestrationError("Backend returned an invalid payment ID; inspect backend before retrying")
            self._payment_id = created_id
        self._event(action, "succeeded", agent=grant.agent, chain=grant.chain, actor=self._requester)
        return result

    def human_approve(self, actor: str, *, payment_id: int) -> dict[str, Any]:
        """Explicit local human-initiated step; never callable as an agent tool."""
        known_actor = actor if isinstance(actor, str) and actor in {"bob", "carol"} else None
        self._consume("human_approve", None, known_actor)
        if known_actor is None or type(payment_id) is not int or payment_id != self._payment_id:
            self._event("human_approve", "denied", actor=known_actor,
                        reason="human_or_payment_scope")
            raise OrchestrationError("Invalid synthetic approver or payment")
        self._event("human_approve", "attempt", actor=actor)
        try:
            result = self._backend.call(actor, "approve", payment_id=payment_id)
        except BackendError as exc:
            self._event("human_approve", "failed", actor=actor, reason="backend_failure", status=exc.status)
            raise
        self._event("human_approve", "succeeded", actor=actor)
        return result
