import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock


DIRECTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DIRECTORY))
from safety_evidence import (Assessment, DENY_ACTIONS, ENDPOINT_SERVICES, POLICY_LAYERS,
                             assess, parse_evidence)


NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
TARGET = {"account_id": "123456789012", "region": "us-east-1", "runtime_id": "finops_lab-abcdefghij", "vpc_id": "vpc-12345678",
          "subnet_ids": ["subnet-12345678"], "security_group_ids": ["sg-12345678"]}


def complete_bundle():
    values = {
        "identity": {"caller_arn": "arn:aws:sts::123456789012:assumed-role/lab/session"},
        "account": {"dedicated_lab_attested": True},
        "deny": {"runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/finops_lab-abcdefghij",
                 "denied_actions": sorted(DENY_ACTIONS), "layers_reviewed": sorted(POLICY_LAYERS),
                 "all_principal_contexts_reviewed": True, "exception_principals": []},
        "network": {"vpc_id": TARGET["vpc_id"], "subnet_ids": list(TARGET["subnet_ids"]),
                    "security_group_ids": list(TARGET["security_group_ids"]),
                    "subnet_routes": {"subnet-12345678": ["local", "gateway_endpoint"]},
                    "routes_complete": True, "ipv6_reviewed": True, "security_groups_reviewed": True},
        "endpoints": {"vpc_id": TARGET["vpc_id"], "services": sorted(ENDPOINT_SERVICES),
                      "interface_dns_reviewed": True, "policies_reviewed": True, "security_groups_reviewed": True},
        "runtime": {"runtime_id": TARGET["runtime_id"], "mmdsv2": True, "managed_s3": False},
    }
    return {"schema_version": 1, "target": copy.deepcopy(TARGET), "records": [
        {"kind": kind, "account_id": TARGET["account_id"], "region": TARGET["region"],
         "observed_at": NOW.isoformat(), "source_ref": "offline-test-reference", "values": payload}
        for kind, payload in values.items()
    ]}


def record(bundle, kind):
    return next(item for item in bundle["records"] if item["kind"] == kind)


class SafetyEvidenceTests(unittest.TestCase):
    def assert_issue(self, bundle, code):
        result = assess(bundle, now=NOW)
        self.assertIn(code, result.issues)
        self.assertEqual(result.checklist, "INCOMPLETE")
        self.assertEqual(result.verdict, "NOT_AUTHORIZED")
        self.assertFalse(result.aws_verified)
        self.assertFalse(result.deployment_authorized)

    def test_complete_consistent_claims_never_authorize_deployment(self):
        result = assess(complete_bundle(), now=NOW)
        self.assertEqual(result.checklist, "CONSISTENT_UNVERIFIED")
        self.assertEqual(result.issues, ())
        self.assertEqual(result.verdict, "NOT_AUTHORIZED")
        self.assertFalse(result.aws_verified)
        self.assertFalse(result.deployment_authorized)
        with self.assertRaises(TypeError):
            Assessment("anything", (), deployment_authorized=True)

    def test_consistent_claims_cannot_open_adapter_gate(self):
        from aws_runtime_adapter import AwsRuntimeAdapter, ControlsUnverified
        from runtime_lifecycle import RuntimeSpec
        client = Mock()
        adapter = AwsRuntimeAdapter(client)
        spec = RuntimeSpec("finops_lab", TARGET["account_id"], TARGET["region"],
                           "123456789012.dkr.ecr.us-east-1.amazonaws.com/lab:v1",
                           "arn:aws:iam::123456789012:role/lab", tuple(TARGET["subnet_ids"]),
                           tuple(TARGET["security_group_ids"]))
        self.assertEqual(assess(complete_bundle(), now=NOW).checklist, "CONSISTENT_UNVERIFIED")
        with self.assertRaises(ControlsUnverified):
            adapter.create(spec, "operation-check")
        self.assertEqual(client.mock_calls, [])

    def test_every_missing_kind_is_rejected(self):
        for kind in ("identity", "account", "deny", "network", "endpoints", "runtime"):
            with self.subTest(kind=kind):
                bundle = complete_bundle()
                bundle["records"] = [item for item in bundle["records"] if item["kind"] != kind]
                self.assert_issue(bundle, "MISSING_RECORDS")

    def test_duplicate_unknown_and_contradictory_records_are_rejected(self):
        bundle = complete_bundle()
        bundle["records"].append(copy.deepcopy(record(bundle, "deny")))
        bundle["records"][-1]["values"]["all_principal_contexts_reviewed"] = False
        self.assert_issue(bundle, "DUPLICATE_RECORD")
        bundle = complete_bundle()
        bundle["records"].append({"kind": "unknown"})
        self.assert_issue(bundle, "INVALID_RECORD")
        bundle = complete_bundle()
        record(bundle, "network")["account_id"] = "999999999999"
        self.assert_issue(bundle, "SCOPE_MISMATCH")
        bundle = complete_bundle()
        record(bundle, "network")["region"] = "us-west-2"
        self.assert_issue(bundle, "SCOPE_MISMATCH")

    def test_freshness_future_and_timezone_validation(self):
        bundle = complete_bundle()
        record(bundle, "deny")["observed_at"] = (NOW - timedelta(seconds=301)).isoformat()
        self.assert_issue(bundle, "STALE_EVIDENCE")
        bundle = complete_bundle()
        record(bundle, "deny")["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
        self.assert_issue(bundle, "FUTURE_EVIDENCE")
        bundle = complete_bundle()
        record(bundle, "deny")["observed_at"] = "2026-12-02T11:59:00"
        self.assert_issue(bundle, "INVALID_TIMESTAMP")
        bundle = complete_bundle()
        record(bundle, "deny")["observed_at"] = "9999-12-31T23:59:59-23:00"
        self.assert_issue(bundle, "INVALID_TIMESTAMP")
        bundle = complete_bundle()
        record(bundle, "deny")["observed_at"] = (NOW - timedelta(seconds=300)).isoformat()
        self.assertEqual(assess(bundle, now=NOW).checklist, "CONSISTENT_UNVERIFIED")
        with self.assertRaises(ValueError):
            assess(bundle, now=datetime(2026, 12, 2))

    def test_reference_missing_and_identity_mismatch_are_rejected(self):
        bundle = complete_bundle()
        record(bundle, "identity")["source_ref"] = ""
        self.assert_issue(bundle, "MISSING_SOURCE_REFERENCE")
        bundle = complete_bundle()
        record(bundle, "identity")["values"]["caller_arn"] = "arn:aws:sts::999999999999:assumed-role/lab/session"
        self.assert_issue(bundle, "INVALID_CALLER_IDENTITY")
        bundle = complete_bundle()
        record(bundle, "identity")["values"]["caller_arn"] = "arn:aws:sts::123456789012:assumed-role/*"
        self.assert_issue(bundle, "INVALID_CALLER_IDENTITY")
        bundle = complete_bundle()
        record(bundle, "identity")["values"]["caller_arn"] = "arn:aws:sts::123456789012:assumed-role/lab"
        self.assert_issue(bundle, "INVALID_CALLER_IDENTITY")
        bundle = complete_bundle()
        record(bundle, "account")["values"]["dedicated_lab_attested"] = "true"
        self.assert_issue(bundle, "LAB_ACCOUNT_NOT_ATTESTED")

    def test_deny_layer_action_exception_and_context_gaps(self):
        changes = [("denied_actions", ["bedrock-agentcore:InvokeAgentRuntime"]),
                   ("denied_actions", ["*"]), ("layers_reviewed", ["identity"]),
                   ("all_principal_contexts_reviewed", False),
                   ("exception_principals", ["arn:aws:iam::123456789012:role/other"])]
        for field, value in changes:
            with self.subTest(field=field, value=value):
                bundle = complete_bundle()
                record(bundle, "deny")["values"][field] = value
                self.assert_issue(bundle, "INVOCATION_DENY_INCOMPLETE")

    def test_network_scope_routes_and_ipv6_ambiguity(self):
        bundle = complete_bundle()
        record(bundle, "network")["values"]["vpc_id"] = "vpc-87654321"
        self.assert_issue(bundle, "NETWORK_EVIDENCE_INCOMPLETE")
        bundle = complete_bundle()
        record(bundle, "network")["values"]["subnet_routes"] = {}
        self.assert_issue(bundle, "ROUTE_SCOPE_INCOMPLETE")
        for target in ("internet_gateway", "nat_gateway", "transit_gateway", "vpc_peering", "egress_only_gateway", "unknown"):
            with self.subTest(route_target=target):
                bundle = complete_bundle()
                record(bundle, "network")["values"]["subnet_routes"]["subnet-12345678"] = ["local", target]
                self.assert_issue(bundle, "ROUTE_TARGET_UNSAFE_OR_AMBIGUOUS")
        bundle = complete_bundle()
        record(bundle, "network")["values"]["ipv6_reviewed"] = False
        self.assert_issue(bundle, "NETWORK_EVIDENCE_INCOMPLETE")
        bundle = complete_bundle()
        record(bundle, "network")["values"]["subnet_ids"] = ["subnet-87654321"]
        self.assert_issue(bundle, "NETWORK_EVIDENCE_INCOMPLETE")

    def test_endpoint_and_runtime_ambiguity_fail_closed(self):
        bundle = complete_bundle()
        record(bundle, "runtime")["values"]["runtime_id"] = "other-abcdefghij"
        self.assert_issue(bundle, "RUNTIME_EVIDENCE_INCOMPLETE_OR_AMBIGUOUS")
        bundle = complete_bundle()
        record(bundle, "deny")["values"]["runtime_arn"] = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/other-abcdefghij"
        self.assert_issue(bundle, "INVOCATION_DENY_INCOMPLETE")
        bundle = complete_bundle()
        record(bundle, "endpoints")["values"]["services"].remove("s3")
        self.assert_issue(bundle, "ENDPOINT_EVIDENCE_INCOMPLETE")
        bundle = complete_bundle()
        record(bundle, "endpoints")["values"]["policies_reviewed"] = False
        self.assert_issue(bundle, "ENDPOINT_EVIDENCE_INCOMPLETE")
        for field, value in (("mmdsv2", None), ("mmdsv2", False), ("managed_s3", None), ("managed_s3", True), ("managed_s3", 0)):
            with self.subTest(field=field, value=value):
                bundle = complete_bundle()
                record(bundle, "runtime")["values"][field] = value
                self.assert_issue(bundle, "RUNTIME_EVIDENCE_INCOMPLETE_OR_AMBIGUOUS")

    def test_bad_input_and_extra_unmodeled_fields_are_not_accepted(self):
        for invalid in (None, [], {"schema_version": True, "target": {}, "records": []}):
            with self.subTest(invalid=invalid):
                self.assertEqual(assess(invalid, now=NOW).verdict, "NOT_AUTHORIZED")
        bundle = complete_bundle()
        record(bundle, "network")["values"]["unexpected"] = "value"
        self.assert_issue(bundle, "NETWORK_EVIDENCE_INCOMPLETE")
        for raw in (b'{"duplicate":1,"duplicate":2}', b'{"n":NaN}', b'[' * 1_000_001):
            with self.subTest(raw_length=len(raw)), self.assertRaises(ValueError):
                parse_evidence(raw)

    def test_no_source_content_or_identifiers_are_in_result(self):
        bundle = complete_bundle()
        record(bundle, "deny")["source_ref"] = "DO-NOT-LEAK-sensitive-source"
        result = json.dumps(assess(bundle, now=NOW).as_dict())
        self.assertNotIn("DO-NOT-LEAK", result)
        self.assertNotIn(TARGET["account_id"], result)
        self.assertNotIn(TARGET["vpc_id"], result)

    def test_cli_is_read_only_and_non_authorizing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = complete_bundle()
            for item in bundle["records"]:
                item["observed_at"] = datetime.now(timezone.utc).isoformat()
            path = root / "evidence.json"
            path.write_text(json.dumps(bundle))
            marker = root / "called"
            for tool in ("aws", "terraform", "docker"):
                executable = root / tool
                executable.write_text('#!/bin/sh\necho called >> "$CALL_MARKER"\n')
                executable.chmod(0o755)
            env = dict(os.environ, PATH=str(root), CALL_MARKER=str(marker))
            result = subprocess.run([sys.executable, str(DIRECTORY / "safety_evidence.py"), str(path)],
                                    capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(result.returncode, 2)
            output = json.loads(result.stdout)
            self.assertEqual(output["verdict"], "NOT_AUTHORIZED")
            self.assertEqual(output["checklist"], "CONSISTENT_UNVERIFIED")
            self.assertFalse(output["deployment_authorized"])
            self.assertFalse(marker.exists())
            missing = subprocess.run([sys.executable, str(DIRECTORY / "safety_evidence.py"), str(root / "secret-name")],
                                     capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(missing.returncode, 2)
            self.assertNotIn("secret-name", missing.stdout + missing.stderr)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
