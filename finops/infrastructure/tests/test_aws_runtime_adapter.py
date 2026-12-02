import copy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import boto3
from botocore.config import Config
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aws_runtime_adapter import (AdapterFailure, AdapterRecoveryRequired, AwsRuntimeAdapter,
                                 ControlsUnverified, ResourceMissing)
from runtime_lifecycle import RuntimeSpec


SPEC = RuntimeSpec(
    name="finops_lab", account_id="123456789012", region="us-east-1",
    image_uri="123456789012.dkr.ecr.us-east-1.amazonaws.com/lab:v1",
    role_arn="arn:aws:iam::123456789012:role/lab-runtime",
    subnets=("subnet-12345678",), security_groups=("sg-12345678",),
)
RUNTIME_ID = "finops_lab-abcdefghij"
ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/" + RUNTIME_ID
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def runtime(s3=False, mmds=False, status="READY"):
    network = SPEC.network()
    if s3 is not None:
        network["networkModeConfig"]["requireServiceS3Endpoint"] = s3
    return {
        "agentRuntimeId": RUNTIME_ID, "agentRuntimeArn": ARN, "agentRuntimeName": SPEC.name,
        "agentRuntimeVersion": "1", "createdAt": NOW, "lastUpdatedAt": NOW,
        "roleArn": SPEC.role_arn, "agentRuntimeArtifact": SPEC.artifact(), "status": status,
        "networkConfiguration": network, "metadataConfiguration": {"requireMMDSV2": mmds},
        "lifecycleConfiguration": {"idleRuntimeSessionTimeout": 900, "maxLifetime": 28800},
        "protocolConfiguration": {"serverProtocol": "HTTP"},
    }


def create_response():
    return {"agentRuntimeId": RUNTIME_ID, "agentRuntimeArn": ARN, "agentRuntimeVersion": "1", "createdAt": NOW, "status": "CREATING"}


def update_response():
    return {"agentRuntimeId": RUNTIME_ID, "agentRuntimeArn": ARN, "agentRuntimeVersion": "2", "createdAt": NOW, "lastUpdatedAt": NOW, "status": "UPDATING"}


class AwsAdapterTests(unittest.TestCase):
    def setUp(self):
        self.client = boto3.client(
            "bedrock-agentcore-control", region_name=SPEC.region,
            aws_access_key_id="fake", aws_secret_access_key="fake",
            endpoint_url="http://127.0.0.1:9", config=Config(retries={"max_attempts": 0}),
        )
        self.stub = Stubber(self.client)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.adapter = AwsRuntimeAdapter(self.client, max_attempts=2, max_polls=2, interval_seconds=0, sleeper=lambda _: None)

    def token(self, op, phase, runtime_id=None):
        return self.adapter._token(op, phase, SPEC, runtime_id)

    def create_request(self, op):
        return {"clientToken": self.token(op, "create"), "agentRuntimeName": SPEC.name,
                "roleArn": SPEC.role_arn, "agentRuntimeArtifact": SPEC.artifact(),
                "networkConfiguration": SPEC.network(), "protocolConfiguration": {"serverProtocol": "HTTP"}}

    def update_request(self, op, s3=False):
        request = {"agentRuntimeId": RUNTIME_ID, "clientToken": self.token(op, "update", RUNTIME_ID),
                   "roleArn": SPEC.role_arn, "agentRuntimeArtifact": SPEC.artifact(),
                   "metadataConfiguration": {"requireMMDSV2": True},
                   "lifecycleConfiguration": {"idleRuntimeSessionTimeout": 900, "maxLifetime": 28800},
                   "protocolConfiguration": {"serverProtocol": "HTTP"}}
        if s3:
            request["networkConfiguration"] = SPEC.network()
            request["networkConfiguration"]["networkModeConfig"]["requireServiceS3Endpoint"] = False
        return request

    def get_response(self, obj):
        self.stub.add_response("get_agent_runtime", obj, {"agentRuntimeId": RUNTIME_ID})

    def test_hard_gate_blocks_all_methods_before_any_client_call(self):
        client = Mock()
        adapter = AwsRuntimeAdapter(client)
        calls = [lambda: adapter.create(SPEC, "operation-gate"),
                 lambda: adapter.read(RUNTIME_ID, SPEC),
                 lambda: adapter.reconcile(RUNTIME_ID, SPEC, "operation-gate"),
                 lambda: adapter.delete(RUNTIME_ID, SPEC, "operation-gate"),
                 lambda: adapter._call("create_agent_runtime")]
        for call in calls:
            with self.assertRaises(ControlsUnverified):
                call()
        client.assert_not_called()
        self.assertEqual(client.mock_calls, [])

    def test_guard_loss_after_creation_retains_runtime_for_recovery(self):
        op = "operation-guard-loss"
        self.stub.add_response("create_agent_runtime", create_response(), self.create_request(op))
        with patch.object(AwsRuntimeAdapter, "_control_gate", side_effect=[None, None, ControlsUnverified("test")]):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.create(SPEC, op)
        self.assertEqual(error.exception.runtime_id, RUNTIME_ID)
        self.assertEqual(error.exception.operation_token, self.token(op, "create"))
        self.stub.assert_no_pending_responses()

    def test_create_update_readback_uses_documented_shapes(self):
        op = "operation-create"
        self.stub.add_response("create_agent_runtime", create_response(), self.create_request(op))
        self.get_response(runtime(s3=False, mmds=False))
        self.stub.add_response("update_agent_runtime", update_response(), self.update_request(op))
        self.get_response(runtime(s3=False, mmds=True))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.assertEqual(self.adapter.create(SPEC, op), RUNTIME_ID)
        self.stub.assert_no_pending_responses()

    def test_legacy_s3_optout_only_on_update(self):
        op = "operation-legacy"
        self.get_response(runtime(s3=True, mmds=False))
        self.stub.add_response("update_agent_runtime", update_response(), self.update_request(op, s3=True))
        self.get_response(runtime(s3=False, mmds=True))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.adapter.reconcile(RUNTIME_ID, SPEC, op)
        self.stub.assert_no_pending_responses()

    def test_reconcile_with_no_drift_avoids_update(self):
        self.get_response(runtime(s3=False, mmds=True))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.assertEqual(self.adapter.reconcile(RUNTIME_ID, SPEC, "operation-no-change"), RUNTIME_ID)
        self.stub.assert_no_pending_responses()

    def test_ambiguous_s3_stops_before_update(self):
        self.get_response(runtime(s3=None))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.reconcile(RUNTIME_ID, SPEC, "operation-ambiguous")
        self.assertEqual(error.exception.runtime_id, RUNTIME_ID)
        self.stub.assert_no_pending_responses()

    def test_drift_is_reported_and_unmanaged_fields_are_refused(self):
        drifted = runtime(s3=False, mmds=False)
        self.get_response(drifted)
        unmanaged = runtime(s3=False, mmds=True)
        unmanaged["environmentVariables"] = {"SENSITIVE": "must-not-be-logged"}
        self.get_response(unmanaged)
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.assertTrue(self.adapter.read(RUNTIME_ID, SPEC)["drift"])
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.reconcile(RUNTIME_ID, SPEC, "operation-unmanaged")
        self.assertNotIn("must-not-be-logged", str(error.exception))
        self.stub.assert_no_pending_responses()

    def test_throttled_create_retries_identical_token(self):
        op = "operation-retry"
        expected = self.create_request(op)
        self.stub.add_client_error("create_agent_runtime", service_error_code="ThrottlingException", http_status_code=429, expected_params=expected)
        self.stub.add_response("create_agent_runtime", create_response(), expected)
        self.get_response(runtime(s3=False, mmds=False))
        self.stub.add_response("update_agent_runtime", update_response(), self.update_request(op))
        self.get_response(runtime(s3=False, mmds=True))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.assertEqual(self.adapter.create(SPEC, op), RUNTIME_ID)
        self.stub.assert_no_pending_responses()

    def test_uncertain_create_failure_preserves_token_and_hides_error(self):
        op = "operation-timeout"
        client = Mock()
        client.create_agent_runtime.side_effect = EndpointConnectionError(endpoint_url="https://sensitive.example")
        adapter = AwsRuntimeAdapter(client, max_attempts=2, interval_seconds=0, sleeper=lambda _: None)
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                adapter.create(SPEC, op)
        self.assertIsNone(error.exception.runtime_id)
        self.assertEqual(error.exception.operation_token, adapter._token(op, "create", SPEC))
        self.assertNotIn("sensitive.example", str(error.exception))
        self.assertEqual(client.create_agent_runtime.call_count, 2)
        self.assertEqual(client.create_agent_runtime.call_args_list[0], client.create_agent_runtime.call_args_list[1])

    def test_readback_failure_preserves_update_recovery_information(self):
        op = "operation-readback"
        self.get_response(runtime(s3=False, mmds=False))
        self.stub.add_response("update_agent_runtime", update_response(), self.update_request(op))
        self.get_response(runtime(s3=False, mmds=False))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.reconcile(RUNTIME_ID, SPEC, op)
        self.assertEqual(error.exception.runtime_id, RUNTIME_ID)
        self.assertEqual(error.exception.operation_token, self.token(op, "update", RUNTIME_ID))
        self.stub.assert_no_pending_responses()

    def test_delete_checks_identity_and_waits_for_not_found(self):
        op = "operation-delete"
        self.get_response(runtime(s3=False, mmds=True))
        self.stub.add_response("delete_agent_runtime", {"status": "DELETING", "agentRuntimeId": RUNTIME_ID},
                               {"agentRuntimeId": RUNTIME_ID, "clientToken": self.token(op, "delete", RUNTIME_ID)})
        self.stub.add_client_error("get_agent_runtime", service_error_code="ResourceNotFoundException", http_status_code=404,
                                   expected_params={"agentRuntimeId": RUNTIME_ID})
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            self.assertIsNone(self.adapter.delete(RUNTIME_ID, SPEC, op))
        self.stub.assert_no_pending_responses()

    def test_missing_runtime_before_delete_requires_recovery(self):
        self.stub.add_client_error("get_agent_runtime", service_error_code="ResourceNotFoundException", http_status_code=404,
                                   expected_params={"agentRuntimeId": RUNTIME_ID})
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired):
                self.adapter.delete(RUNTIME_ID, SPEC, "operation-missing")
        self.stub.assert_no_pending_responses()

    def test_poll_timeout_does_not_delete_or_update(self):
        self.get_response(runtime(status="CREATING"))
        self.get_response(runtime(status="CREATING"))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterFailure):
                self.adapter.read(RUNTIME_ID, SPEC)
        self.stub.assert_no_pending_responses()

    def test_wrong_create_arn_requires_recovery_without_further_calls(self):
        op = "operation-wrong-account"
        response = create_response()
        response["agentRuntimeArn"] = ARN.replace(SPEC.account_id, "999999999999")
        self.stub.add_response("create_agent_runtime", response, self.create_request(op))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.create(SPEC, op)
        self.assertIsNone(error.exception.runtime_id)
        self.stub.assert_no_pending_responses()

    def test_delete_timeout_requires_recovery(self):
        op = "operation-delete-timeout"
        self.get_response(runtime(s3=False, mmds=True))
        self.stub.add_response("delete_agent_runtime", {"status": "DELETING", "agentRuntimeId": RUNTIME_ID},
                               {"agentRuntimeId": RUNTIME_ID, "clientToken": self.token(op, "delete", RUNTIME_ID)})
        self.get_response(runtime(status="DELETING", mmds=True))
        self.get_response(runtime(status="DELETING", mmds=True))
        with patch.object(AwsRuntimeAdapter, "_control_gate", return_value=None):
            with self.assertRaises(AdapterRecoveryRequired) as error:
                self.adapter.delete(RUNTIME_ID, SPEC, op)
        self.assertEqual(error.exception.phase, "delete")
        self.stub.assert_no_pending_responses()

    def test_malformed_and_wrong_account_readbacks_fail_closed(self):
        original = runtime(s3=False, mmds=True)
        cases = []
        wrong = copy.deepcopy(original)
        wrong["agentRuntimeArn"] = ARN.replace(SPEC.account_id, "999999999999")
        cases.append(wrong)
        unknown = copy.deepcopy(original)
        unknown["networkConfiguration"]["networkModeConfig"]["unexpected"] = "value"
        cases.append(unknown)
        metadata = copy.deepcopy(original)
        metadata["metadataConfiguration"]["requireMMDSV2"] = "yes"
        cases.append(metadata)
        protocol = copy.deepcopy(original)
        protocol.pop("protocolConfiguration")
        cases.append(protocol)
        for item in cases:
            with self.subTest(item=item), self.assertRaises(AdapterFailure):
                self.adapter._inspect(item, RUNTIME_ID, SPEC)


if __name__ == "__main__":
    unittest.main()
