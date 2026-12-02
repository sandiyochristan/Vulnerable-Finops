import importlib.util
import socket
import subprocess
import sys
import json
import tempfile
import threading
import unittest
from pathlib import Path

import uvicorn

from orchestrator import BackendError, LoopbackBackend, OrchestrationError, Workflow


class StubBackend:
    def __init__(self):
        self.calls = []

    def call(self, actor, action, **kwargs):
        self.calls.append((actor, action, kwargs))
        return {"id": 7, "status": "draft"}


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.backend = StubBackend()
        self.flow = Workflow(self.backend, "alice")

    def test_scope_never_widens(self):
        child = self.flow.delegate(self.flow.root, "request_agent", {"read"})
        with self.assertRaises(OrchestrationError):
            self.flow.delegate(child, "payment_agent", {"create", "read"})
        with self.assertRaises(OrchestrationError):
            self.flow.call(child, "create", payment={"beneficiary": "Example", "amount_cents": 1, "currency": "USD"})
        self.assertEqual(self.flow.trace[-2]["reason"], "scope_widening")
        self.assertEqual(self.flow.trace[-1]["reason"], "tool_scope")
        self.assertEqual(self.backend.calls, [])

    def test_graph_and_depth_and_bad_grants(self):
        with self.assertRaises(OrchestrationError):
            self.flow.delegate(self.flow.root, "payment_agent", {"read"})
        with self.assertRaises(OrchestrationError):
            self.flow.call("bogus", "read", payment_id=1)
        limited = Workflow(self.backend, "alice", max_depth=0)
        with self.assertRaises(OrchestrationError):
            limited.delegate(limited.root, "request_agent", {"read"})
        self.assertEqual(limited.trace[-1]["reason"], "depth_limit")
        self.assertFalse(self.backend.calls)

    def test_step_limit_counts_denials(self):
        flow = Workflow(self.backend, "alice", max_steps=1)
        with self.assertRaises(OrchestrationError):
            flow.call(flow.root, "approve", payment_id=1)
        with self.assertRaises(OrchestrationError):
            flow.delegate(flow.root, "request_agent", {"read"})
        self.assertEqual(flow.trace[-1]["reason"], "step_limit")
        self.assertFalse(self.backend.calls)

    def test_resource_scope_and_no_autonomous_approval_or_execution(self):
        created = self.flow.call(self.flow.root, "create", payment={"beneficiary": "Secret demo", "amount_cents": 1, "currency": "USD"})
        for action in ["approve", "execute"]:
            with self.assertRaises(OrchestrationError):
                self.flow.call(self.flow.root, action, payment_id=created["id"])
        with self.assertRaises(OrchestrationError):
            self.flow.call(self.flow.root, "read", payment_id=8)
        with self.assertRaises(OrchestrationError):
            self.flow.human_approve("alice", payment_id=7)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertNotIn("Secret demo", str(self.flow.trace))
        self.assertTrue(all(event["requester"] == "alice" for event in self.flow.trace))

    def test_trace_is_copied_and_payloads_invalid(self):
        trace = self.flow.trace
        trace[0]["chain"].append("forged")
        self.assertEqual(self.flow.trace[0]["chain"], ["coordinator"])
        with self.assertRaises(OrchestrationError):
            self.flow.call(self.flow.root, "create", payment={"amount_cents": object()})
        with self.assertRaises(OrchestrationError):
            self.flow.call(self.flow.root, ["read"], payment_id=1)
        with self.assertRaises(OrchestrationError):
            self.flow.human_approve([], payment_id=1)
        self.assertFalse(self.backend.calls)


class BackendIntegrationTests(unittest.TestCase):
    def test_full_workflow_with_explicit_human_approval(self):
        backend_path = Path(__file__).resolve().parent.parent / "backend" / "app.py"
        spec = importlib.util.spec_from_file_location("orchestration_backend_app", backend_path)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(backend_path.parent))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as temp:
            app = module.create_app(db_path=str(Path(temp) / "demo.db"), allow_stale=False)
            started = threading.Event()

            async def monitored(scope, receive, send):
                async def monitor(message):
                    if message["type"] == "lifespan.startup.complete":
                        started.set()
                    await send(message)
                await app(scope, receive, monitor)

            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(monitored, log_level="error", proxy_headers=False))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(10), "backend did not start")
                flow = Workflow(LoopbackBackend(port), "alice")
                requester = flow.delegate(flow.root, "request_agent", {"create", "submit", "read"})
                payment_agent = flow.delegate(requester, "payment_agent", {"create", "submit"})
                reviewer = flow.delegate(flow.root, "review_agent", {"read"})
                payment = flow.call(payment_agent, "create", payment={"beneficiary": "Example supplier", "amount_cents": 1234, "currency": "USD"})
                payment_id = payment["id"]
                self.assertEqual(payment["creator"], "alice")
                submitted = flow.call(payment_agent, "submit", payment_id=payment_id)
                self.assertEqual(submitted["status"], "submitted")
                self.assertEqual(flow.call(reviewer, "read", payment_id=payment_id)["status"], "submitted")
                with self.assertRaises(OrchestrationError):
                    flow.call(reviewer, "approve", payment_id=payment_id)
                with self.assertRaises(BackendError) as denied:
                    flow.human_approve("carol", payment_id=payment_id)
                self.assertEqual(denied.exception.status, 403)
                self.assertEqual(flow.human_approve("bob", payment_id=payment_id)["status"], "submitted")
                approved = flow.human_approve("carol", payment_id=payment_id)
                self.assertEqual(approved["status"], "approved")
                self.assertEqual([entry["actor"] for entry in approved["approvals"]], ["bob", "carol"])
                events = flow.trace
                self.assertTrue(all(item["requester"] == "alice" and item["correlation_id"] == flow.correlation_id for item in events))
                self.assertTrue(any(item["chain"] == ["coordinator", "request_agent", "payment_agent"] and item["operation"] == "submit" and item["actor"] == "alice" for item in events))
                self.assertTrue(any(item["operation"] == "human_approve" and item["decision"] == "failed" and item["backend_status"] == 403 for item in events))
                self.assertTrue(any(item["operation"] == "human_approve" and item["actor"] == "bob" and item["decision"] == "succeeded" for item in events))
                demo = subprocess.run([sys.executable, str(Path(__file__).with_name("demo.py")), "--port", str(port)],
                                      check=True, capture_output=True, text=True, timeout=15)
                demo_result = json.loads(demo.stdout)
                self.assertEqual(demo_result["status"], "submitted")
                self.assertFalse(any(event["operation"] == "human_approve" for event in demo_result["trace"]))
                actual = LoopbackBackend(port).call("alice", "read", payment_id=demo_result["payment_id"])
                self.assertEqual(actual["status"], "submitted")
                self.assertEqual(actual["approvals"], [])
                from planner import BedrockConverseProvider, confirmation_code, execute_confirmed

                class MockConverse:
                    def converse(self, **kwargs):
                        payload = json.dumps({"action": "create_and_submit", "payment": {"beneficiary": "Synthetic planner", "amount_cents": 4321, "currency": "USD"}})
                        return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [{"text": payload}]}}}

                planner_flow = Workflow(LoopbackBackend(port), "alice")
                proposal = BedrockConverseProvider("mock", "us-east-1", client=MockConverse()).propose("Submit synthetic invoice")
                planned_payment = execute_confirmed(planner_flow, proposal, "APPROVE " + confirmation_code(planner_flow, proposal))
                self.assertEqual(planned_payment["status"], "submitted")
                self.assertEqual(planned_payment["creator"], "alice")
                self.assertEqual(planned_payment["approvals"], [])
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
