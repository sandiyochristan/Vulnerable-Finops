import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_aws_evidence_collector as fixture
from aws_evidence_collector import AwsEvidenceCollector, CollectionError, CollectionTarget, UNVERIFIED
from aws_runtime_adapter import AwsRuntimeAdapter, ControlsUnverified
from lifecycle_review import ReviewReceipt, collect_and_review, inspect_inventory
from runtime_lifecycle import RuntimeSpec


TARGET = fixture.TARGET
SECRET = "DO-NOT-EXPOSE-TEST-SECRET"


def snapshot():
    now = datetime.now(timezone.utc).isoformat()
    target = {"account_id": TARGET.account_id, "region": TARGET.region, "vpc_id": TARGET.vpc_id, "runtime_id": TARGET.runtime_id}
    return {
        "schema_version": 1, "collection_status": "READS_RETURNED_NONATOMIC",
        "deployment_authorized": False, "isolation_verified": False, "invocation_deny_verified": False,
        "caller_account_and_arn_match": True, "caller_arn_sha256": hashlib.sha256(TARGET.caller_arn.encode()).hexdigest(),
        "started_at": now, "completed_at": now, "target": target, "vpc": {"vpc_id": TARGET.vpc_id},
        "subnets": [{"subnet_id": x} for x in TARGET.subnet_ids],
        "security_groups": [{"group_id": x} for x in TARGET.security_group_ids],
        "route_tables": [{"route_table_id": "rtb-11111111", "routes": []}],
        "subnet_route_tables": [{"subnet_id": x, "route_table_id": "rtb-11111111", "association": "main_implicit"} for x in TARGET.subnet_ids],
        "vpc_endpoints": [],
        "runtime": {"runtime_id": TARGET.runtime_id,
                    "arn": f"arn:aws:bedrock-agentcore:{TARGET.region}:{TARGET.account_id}:runtime/{TARGET.runtime_id}",
                    "network_mode": "VPC", "subnet_ids": sorted(TARGET.subnet_ids),
                    "security_group_ids": sorted(TARGET.security_group_ids), "mmdsv2": True, "managed_s3": False},
        "unverified_controls": list(UNVERIFIED),
    }


class LifecycleReviewTests(unittest.TestCase):
    def setUp(self):
        self.collector = AwsEvidenceCollector(Mock(), Mock(), Mock())
        self.mutation_client = Mock()
        self.adapter = AwsRuntimeAdapter(self.mutation_client)
        self.spec = RuntimeSpec("finops_lab", TARGET.account_id, TARGET.region,
                                f"{TARGET.account_id}.dkr.ecr.{TARGET.region}.amazonaws.com/lab:v1",
                                f"arn:aws:iam::{TARGET.account_id}:role/lab", TARGET.subnet_ids, TARGET.security_group_ids)

    def assert_non_authorizing(self, receipt):
        self.assertEqual(receipt.verdict, "NOT_AUTHORIZED")
        self.assertFalse(receipt.deployment_authorized)
        self.assertFalse(receipt.aws_isolation_verified)
        self.assertFalse(receipt.invocation_deny_verified)
        self.assertFalse(receipt.adapter_invoked)
        self.assertFalse(receipt.attestations_created)
        self.assertFalse(receipt.resource_details_exposed)
        with self.assertRaises(ControlsUnverified):
            self.adapter.create(self.spec, "operation-review")
        self.assertEqual(self.mutation_client.mock_calls, [])

    def test_consistent_inventory_is_not_an_attestation_or_authorization(self):
        item = snapshot()
        item["vpc"]["secret"] = SECRET
        with patch.object(self.collector, "collect", return_value=item) as collect, patch("safety_evidence.assess") as attest:
            receipt = collect_and_review(self.collector, TARGET)
        collect.assert_called_once_with(TARGET)
        attest.assert_not_called()
        self.assertEqual(receipt.result, "INVENTORY_RECEIVED_UNVERIFIED")
        self.assert_non_authorizing(receipt)
        rendered = json.dumps(receipt.as_dict())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn(TARGET.account_id, rendered)
        self.assertNotIn(TARGET.vpc_id, rendered)
        self.assertNotIn(TARGET.runtime_id, rendered)

    def test_actual_collector_with_stubs_is_reviewed_without_mutation(self):
        case = fixture.CollectorTests("test_pagination_mapping_sanitization_and_unknowns")
        case.setUp()
        self.addCleanup(case.doCleanups)
        result = fixture.runtime()
        result["networkConfiguration"]["networkModeConfig"]["requireServiceS3Endpoint"] = False
        case.queue_full(runtime_override=result)
        with patch.object(case.ec2, "create_vpc") as mutation, patch.object(case.agent, "create_agent_runtime") as runtime_mutation:
            receipt = collect_and_review(case.collector, fixture.TARGET)
            self.assertEqual(receipt.result, "INVENTORY_RECEIVED_UNVERIFIED")
            with self.assertRaises(ControlsUnverified):
                AwsRuntimeAdapter(case.agent).create(self.spec, "operation-review")
            mutation.assert_not_called()
            runtime_mutation.assert_not_called()
        for stub in (case.sts_stub, case.ec2_stub, case.agent_stub):
            stub.assert_no_pending_responses()
        self.assert_non_authorizing(receipt)
        self.assertNotIn(fixture.SECRET, json.dumps(receipt.as_dict()))

    def test_incomplete_collector_inventory_remains_blocked(self):
        for change in ("missing", "null_s3", "wrong_scope", "unknowns_missing", "routes_missing", "mismatched_hash"):
            with self.subTest(change=change):
                item = snapshot()
                if change == "missing":
                    item.pop("vpc")
                elif change == "null_s3":
                    item["runtime"]["managed_s3"] = None
                elif change == "wrong_scope":
                    item["target"]["account_id"] = "999999999999"
                elif change == "unknowns_missing":
                    item["unverified_controls"] = []
                elif change == "routes_missing":
                    item["route_tables"][0]["routes"] = None
                else:
                    item["caller_arn_sha256"] = "bad"
                with patch.object(self.collector, "collect", return_value=item):
                    receipt = collect_and_review(self.collector, TARGET)
                self.assertEqual(receipt.result, "INVENTORY_INCOMPLETE")
                self.assert_non_authorizing(receipt)

    def test_unsafe_observations_are_not_promoted_to_positive_claims(self):
        item = snapshot()
        item["runtime"]["mmdsv2"] = False
        item["runtime"]["managed_s3"] = True
        with patch.object(self.collector, "collect", return_value=item):
            receipt = collect_and_review(self.collector, TARGET)
        self.assertEqual(receipt.result, "INVENTORY_RECEIVED_UNVERIFIED")
        self.assert_non_authorizing(receipt)
        self.assertNotIn("mmdsv2", json.dumps(receipt.as_dict()))

    def test_collection_failure_is_sanitized_and_non_authorizing(self):
        for error in (CollectionError("CALLER_MISMATCH"), RuntimeError(SECRET)):
            with self.subTest(error_type=type(error)):
                with patch.object(self.collector, "collect", side_effect=error):
                    receipt = collect_and_review(self.collector, TARGET)
                self.assertEqual(receipt.result, "COLLECTION_FAILED")
                self.assertNotIn(SECRET, json.dumps(receipt.as_dict()))
                self.assertNotIn("CALLER_MISMATCH", json.dumps(receipt.as_dict()))
                self.assert_non_authorizing(receipt)

    def test_stubbed_caller_mismatch_fails_without_resource_reads(self):
        case = fixture.CollectorTests("test_wrong_caller_stops_before_network_reads")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.identity(account="999999999999")
        with patch.object(case.ec2, "describe_vpcs") as read, patch.object(case.agent, "create_agent_runtime") as mutation:
            receipt = collect_and_review(case.collector, fixture.TARGET)
            read.assert_not_called()
            mutation.assert_not_called()
        self.assertEqual(receipt.result, "COLLECTION_FAILED")
        self.assert_non_authorizing(receipt)
        case.sts_stub.assert_no_pending_responses()

    def test_invalid_inputs_never_call_collector_or_adapter(self):
        invalid = CollectionTarget("invalid", TARGET.caller_arn, TARGET.region, TARGET.vpc_id,
                                   TARGET.subnet_ids, TARGET.security_group_ids, TARGET.runtime_id)
        with patch.object(self.collector, "collect") as collect:
            receipt = collect_and_review(self.collector, invalid)
        collect.assert_not_called()
        self.assertEqual(receipt.result, "INVALID_TARGET")
        self.assert_non_authorizing(receipt)
        with patch.object(self.collector, "collect") as collect:
            self.assertEqual(collect_and_review(self.collector, object()).result, "INVALID_INPUT")
        collect.assert_not_called()

    def test_timestamps_and_contradictory_flags_fail_closed(self):
        for change in ("stale", "future", "naive", "reversed", "authorization", "schema"):
            with self.subTest(change=change):
                item = snapshot()
                if change == "stale":
                    old = (datetime.now(timezone.utc) - timedelta(seconds=301)).isoformat()
                    item["started_at"] = old
                    item["completed_at"] = old
                elif change == "future":
                    item["completed_at"] = (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat()
                elif change == "naive":
                    item["started_at"] = "2026-12-02T11:00:00"
                elif change == "reversed":
                    item["started_at"] = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
                elif change == "authorization":
                    item["deployment_authorized"] = True
                else:
                    item["schema_version"] = True
                receipt = inspect_inventory(TARGET, item)
                self.assertEqual(receipt.result, "INVENTORY_INCOMPLETE")
                self.assert_non_authorizing(receipt)

    def test_malformed_routes_and_duplicate_ids_fail_without_exception(self):
        for change in ("route_reference_list", "association_list", "duplicate_subnet", "non_dict_route"):
            with self.subTest(change=change):
                item = snapshot()
                if change == "route_reference_list":
                    item["subnet_route_tables"][0]["route_table_id"] = []
                elif change == "association_list":
                    item["subnet_route_tables"][0]["association"] = []
                elif change == "duplicate_subnet":
                    item["subnets"].append(copy.deepcopy(item["subnets"][0]))
                else:
                    item["route_tables"] = [None]
                receipt = inspect_inventory(TARGET, item)
                self.assertEqual(receipt.result, "INVENTORY_INCOMPLETE")
                self.assert_non_authorizing(receipt)

    def test_fixed_receipt_cannot_be_constructed_as_authorizing(self):
        with self.assertRaises(TypeError):
            ReviewReceipt("INVENTORY_RECEIVED_UNVERIFIED", deployment_authorized=True)
        with self.assertRaises(ValueError):
            ReviewReceipt(SECRET)
        self.assert_non_authorizing(ReviewReceipt("INVENTORY_INCOMPLETE"))


if __name__ == "__main__":
    unittest.main()
