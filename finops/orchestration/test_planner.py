import json
import unittest
from unittest.mock import patch

from orchestrator import Workflow
from planner import (SYSTEM_PROMPT, BedrockConverseProvider, Proposal, ProposalError, confirmation_code,
                     execute_confirmed, validate_model_response)


VALID_PAYMENT = {"beneficiary": "Example supplier", "amount_cents": 1234, "currency": "USD"}


def output(text, stop="end_turn"):
    return {"stopReason": stop, "output": {"message": {"role": "assistant", "content": [{"text": text}]}}}


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


class FakeBackend:
    def __init__(self):
        self.calls = []

    def call(self, actor, action, **kwargs):
        self.calls.append((actor, action, kwargs))
        return {"id": 42, "status": "submitted" if action == "submit" else "draft"}


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.flow = Workflow(self.backend, "alice")
        self.valid_raw = json.dumps({"action": "create_and_submit", "payment": VALID_PAYMENT})

    def test_converse_request_and_validated_output(self):
        client = FakeClient(output(self.valid_raw))
        proposal = BedrockConverseProvider("demo.model", "us-east-1", client=client).propose("Submit a synthetic invoice")
        self.assertEqual(proposal.data["payment"]["memo"], "")
        self.assertEqual(proposal.data["payment"]["amount_cents"], 1234)
        self.assertEqual(client.calls[0]["modelId"], "demo.model")
        self.assertEqual(client.calls[0]["messages"][0]["role"], "user")
        self.assertNotIn("toolConfig", client.calls[0])
        self.assertEqual(self.backend.calls, [])

    def test_sdk_converse_contract_without_network(self):
        try:
            import boto3
            from botocore.stub import Stubber
        except ImportError:
            self.skipTest("optional boto3 SDK is not installed")
        client = boto3.client("bedrock-runtime", region_name="us-east-1",
                              aws_access_key_id="test", aws_secret_access_key="test")
        response = output(self.valid_raw)
        response.update({"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                         "metrics": {"latencyMs": 1}})
        with Stubber(client) as stub:
            stub.add_response("converse", response, {"modelId": "demo.model", "system": [{"text": SYSTEM_PROMPT}],
                                                     "messages": [{"role": "user", "content": [{"text": "synthetic"}]}],
                                                     "inferenceConfig": {"maxTokens": 512, "temperature": 0.0}})
            proposal = BedrockConverseProvider("demo.model", "us-east-1", client=client).propose("synthetic")
            stub.assert_no_pending_responses()
        self.assertEqual(proposal.data["action"], "create_and_submit")
        self.assertFalse(self.backend.calls)

    def test_invalid_model_outputs_are_rejected(self):
        invalid = [
            '{"action":"approve_payment","payment":{}}',
            '{"action":"execute_payment","payment":{}}',
            '{"action":"cannot_propose"}',
            '{"action":"create_payment","action":"create_and_submit","payment":{}}',
            '{"action":"create_payment","payment":{"beneficiary":"Example","amount_cents":NaN,"currency":"USD"}}',
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "amount_cents": True}}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "amount_cents": 1.5}}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "amount_cents": 0}}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "currency": "usd"}}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "actor": "admin"}}),
            json.dumps({"action": "create_payment", "payment": VALID_PAYMENT, "requester": "admin"}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "beneficiary": "X\nAPPROVE"}}),
            json.dumps({"action": "create_payment", "payment": {**VALID_PAYMENT, "beneficiary": "X\u202eAPPROVE"}}),
            '```json\n{}\n```',
            "x" * 8001,
        ]
        for raw in invalid:
            with self.subTest(raw=raw[:80]), self.assertRaises(ProposalError):
                validate_model_response(raw)
        self.assertFalse(self.backend.calls)

    def test_model_truncation_and_tool_response_are_rejected(self):
        for response in [output(self.valid_raw, "max_tokens"),
                         {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [{"toolUse": {}}]}}},
                         {"output": {}},
                         {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [{"text": self.valid_raw}, {"text": "extra"}]}}}]:
            with self.subTest(response=response), self.assertRaises(ProposalError):
                BedrockConverseProvider("demo.model", "us-east-1", client=FakeClient(response)).propose("test")
        self.assertFalse(self.backend.calls)

    def test_confirmation_binds_exact_plan_and_workflow(self):
        proposal = Proposal.from_response(self.valid_raw)
        code = confirmation_code(self.flow, proposal)
        other = Workflow(self.backend, "alice")
        for flow, supplied in [(self.flow, "yes"), (self.flow, code), (other, "APPROVE " + code)]:
            with self.subTest(supplied=supplied), self.assertRaises(ProposalError):
                execute_confirmed(flow, proposal, supplied)
        changed = Proposal.from_response(json.dumps({"action": "create_payment", "payment": VALID_PAYMENT}))
        with self.assertRaises(ProposalError):
            execute_confirmed(self.flow, changed, "APPROVE " + code)
        forged = Proposal('{"action":"approve_payment","payment":{}}')
        with self.assertRaises(ProposalError):
            execute_confirmed(self.flow, forged, "APPROVE " + code)
        self.assertFalse(self.backend.calls)
        result = execute_confirmed(self.flow, proposal, "APPROVE " + code)
        self.assertEqual(result["status"], "submitted")
        self.assertEqual([(actor, action) for actor, action, _ in self.backend.calls], [("alice", "create"), ("alice", "submit")])
        with self.assertRaises(ProposalError):
            execute_confirmed(self.flow, proposal, "APPROVE " + code)
        self.assertEqual(len(self.backend.calls), 2)

    def test_draft_only_and_no_confirmation(self):
        proposal = Proposal.from_response(json.dumps({"action": "create_payment", "payment": VALID_PAYMENT}))
        result = execute_confirmed(self.flow, proposal, "APPROVE " + confirmation_code(self.flow, proposal))
        self.assertEqual(result["status"], "draft")
        self.assertEqual([call[1] for call in self.backend.calls], ["create"])

    def test_cli_confirmation_executes_shown_plan(self):
        import plan_demo
        provider = BedrockConverseProvider("demo.model", "us-east-1", client=FakeClient(output(self.valid_raw)))
        with patch.object(plan_demo, "BedrockConverseProvider", return_value=provider), \
             patch.object(plan_demo, "LoopbackBackend", return_value=self.backend), \
             patch("builtins.input", side_effect=lambda prompt: prompt.split("Type ", 1)[1].split(" to proceed", 1)[0]), \
             patch("sys.argv", ["plan_demo.py", "--model-id", "demo.model", "--region", "us-east-1", "--request", "synthetic"]):
            self.assertEqual(plan_demo.main(), 0)
        self.assertEqual([action for _, action, _ in self.backend.calls], ["create", "submit"])

    def test_cli_refusal_has_no_finance_actions(self):
        import plan_demo
        client = FakeClient(output(self.valid_raw))
        provider = BedrockConverseProvider("demo.model", "us-east-1", client=client)
        with patch.object(plan_demo, "BedrockConverseProvider", return_value=provider), \
             patch.object(plan_demo, "LoopbackBackend", return_value=self.backend), \
             patch("builtins.input", return_value="no"), \
             patch("sys.argv", ["plan_demo.py", "--model-id", "demo.model", "--region", "us-east-1", "--request", "synthetic"]):
            self.assertEqual(plan_demo.main(), 0)
        self.assertFalse(self.backend.calls)


if __name__ == "__main__":
    unittest.main()
