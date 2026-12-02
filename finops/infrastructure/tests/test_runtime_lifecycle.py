from dataclasses import replace
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_lifecycle import (LifecycleError, OfflineRuntimeLifecycle, RecoveryRequired,
                               RuntimeSpec, SimulatedAgentCore, SimulatedDenyGuard)


SPEC = RuntimeSpec(
    name="finops_lab", account_id="123456789012", region="us-east-1",
    image_uri="123456789012.dkr.ecr.us-east-1.amazonaws.com/lab:v1",
    role_arn="arn:aws:iam::123456789012:role/lab-runtime",
    subnets=("subnet-12345678",), security_groups=("sg-12345678",),
)


class RuntimeLifecycleTests(unittest.TestCase):
    def setup_runtime(self, s3=False, attempts=3):
        client, guard = SimulatedAgentCore(s3), SimulatedDenyGuard()
        lifecycle = OfflineRuntimeLifecycle(client, guard, attempts)
        return client, guard, lifecycle

    def test_rejects_real_or_other_clients_and_guards(self):
        with self.assertRaises(TypeError):
            OfflineRuntimeLifecycle(object(), SimulatedDenyGuard())
        with self.assertRaises(TypeError):
            OfflineRuntimeLifecycle(SimulatedAgentCore(), object())
        with self.assertRaises(ValueError):
            OfflineRuntimeLifecycle(SimulatedAgentCore(), SimulatedDenyGuard(), 0)

    def test_create_no_managed_gateway_enforces_mmds_and_reads_back(self):
        client, guard, manager = self.setup_runtime(False)
        runtime_id = manager.create(SPEC, "operation-001")
        self.assertEqual(manager.read(runtime_id, SPEC), {"drift": False, "mmdsv2": True, "managed_s3": False})
        create = next(request for method, request in client.requests if method == "create")
        update = next(request for method, request in client.requests if method == "update")
        self.assertNotIn("metadataConfiguration", create)
        self.assertNotIn("requireServiceS3Endpoint", create["networkConfiguration"]["networkModeConfig"])
        self.assertNotIn("networkConfiguration", update)
        self.assertTrue(update["metadataConfiguration"]["requireMMDSV2"])
        self.assertGreaterEqual(guard.checks, len(client.requests))

    def test_legacy_gateway_is_disabled_on_update_and_verified(self):
        client, _, manager = self.setup_runtime(True)
        runtime_id = manager.create(SPEC, "operation-002")
        update = next(req for method, req in client.requests if method == "update")
        self.assertIs(update["networkConfiguration"]["networkModeConfig"]["requireServiceS3Endpoint"], False)
        self.assertFalse(manager.read(runtime_id, SPEC)["drift"])

    def test_ambiguous_gateway_blocks_without_update(self):
        client, _, manager = self.setup_runtime(None)
        with self.assertRaises(RecoveryRequired) as result:
            manager.create(SPEC, "operation-003")
        self.assertEqual(result.exception.phase, "reconcile")
        self.assertEqual(result.exception.runtime_id, "finops_lab-abcdefghij")
        self.assertFalse(any(name == "update" for name, _ in client.requests))
        self.assertIn(result.exception.runtime_id, client.records)

    def test_guard_missing_blocks_every_api_call(self):
        client, guard, manager = self.setup_runtime()
        guard.active = False
        with self.assertRaises(RecoveryRequired):
            manager.create(SPEC, "operation-004")
        self.assertEqual(client.requests, [])

    def test_guard_loss_after_create_blocks_update_and_preserves_id(self):
        client, guard, manager = self.setup_runtime()
        guard.fail_at = 3
        with self.assertRaises(RecoveryRequired) as result:
            manager.create(SPEC, "operation-005")
        self.assertIsNotNone(result.exception.runtime_id)
        self.assertEqual([name for name, _ in client.requests], ["create"])

    def test_invalid_specification_is_rejected_before_calls(self):
        client, _, manager = self.setup_runtime()
        for spec in (replace(SPEC, image_uri="other"), replace(SPEC, role_arn="*"), replace(SPEC, subnets=()), replace(SPEC, security_groups=("sg-*",)), replace(SPEC, name="bad-name"), replace(SPEC, account_id="123")):
            with self.subTest(spec=spec), self.assertRaises(LifecycleError):
                manager.create(spec, "operation-006")
        with self.assertRaises(LifecycleError):
            manager.create(SPEC, "short")
        self.assertEqual(client.requests, [])

    def test_read_detects_metadata_role_and_image_drift(self):
        client, _, manager = self.setup_runtime()
        runtime_id = manager.create(SPEC, "operation-007")
        record = client.records[runtime_id]
        record["metadataConfiguration"] = {"requireMMDSV2": False}
        self.assertTrue(manager.read(runtime_id, SPEC)["drift"])
        record["metadataConfiguration"] = {"requireMMDSV2": True}
        record["roleArn"] = "arn:aws:iam::123456789012:role/other"
        self.assertTrue(manager.read(runtime_id, SPEC)["drift"])
        record["roleArn"] = SPEC.role_arn
        record["agentRuntimeArtifact"] = {"containerConfiguration": {"containerUri": "unexpected"}}
        self.assertTrue(manager.read(runtime_id, SPEC)["drift"])

    def test_network_drift_and_unmodeled_fields_fail_without_update(self):
        for change in ("network", "unknown"):
            with self.subTest(change=change):
                client, _, manager = self.setup_runtime()
                runtime_id = manager.create(SPEC, "operation-008")
                if change == "network":
                    client.records[runtime_id]["networkConfiguration"]["networkModeConfig"]["subnets"] = ["subnet-87654321"]
                else:
                    client.records[runtime_id]["environmentVariables"] = {"unexpected": "value"}
                before = len([x for x in client.requests if x[0] == "update"])
                with self.assertRaises(RecoveryRequired):
                    manager.reconcile(runtime_id, SPEC, "operation-009")
                self.assertEqual(before, len([x for x in client.requests if x[0] == "update"]))

    def test_nested_unknown_fields_are_never_overwritten(self):
        for change in ("network", "metadata", "artifact"):
            with self.subTest(change=change):
                client, _, manager = self.setup_runtime()
                runtime_id = manager.create(SPEC, "operation-nested")
                record = client.records[runtime_id]
                if change == "network":
                    record["networkConfiguration"]["networkModeConfig"]["unknown"] = "value"
                elif change == "metadata":
                    record["metadataConfiguration"]["unknown"] = "value"
                else:
                    record["agentRuntimeArtifact"]["containerConfiguration"]["unknown"] = "value"
                before = len([x for x in client.requests if x[0] == "update"])
                with self.assertRaises(RecoveryRequired):
                    manager.reconcile(runtime_id, SPEC, "operation-nested-update")
                self.assertEqual(before, len([x for x in client.requests if x[0] == "update"]))

    def test_malformed_readback_is_not_treated_as_safe(self):
        client, _, manager = self.setup_runtime()
        runtime_id = manager.create(SPEC, "operation-malformed")
        record = client.records[runtime_id]
        record["metadataConfiguration"] = None
        self.assertTrue(manager.read(runtime_id, SPEC)["drift"])
        record["metadataConfiguration"] = "invalid"
        with self.assertRaises(LifecycleError):
            manager.read(runtime_id, SPEC)
        record["metadataConfiguration"] = {"requireMMDSV2": True}
        record["networkConfiguration"]["networkModeConfig"]["subnets"] = [None]
        with self.assertRaises(RecoveryRequired):
            manager.reconcile(runtime_id, SPEC, "operation-bad-network")
        record["networkConfiguration"] = None
        with self.assertRaises(LifecycleError):
            manager.read(runtime_id, SPEC)

    def test_reconcile_updates_changed_image_and_role(self):
        client, _, manager = self.setup_runtime()
        runtime_id = manager.create(SPEC, "operation-010")
        desired = replace(SPEC, image_uri=SPEC.image_uri.replace("v1", "v2"), role_arn=SPEC.role_arn + "-new")
        self.assertTrue(manager.read(runtime_id, desired)["drift"])
        manager.reconcile(runtime_id, desired, "operation-011")
        self.assertFalse(manager.read(runtime_id, desired)["drift"])
        self.assertEqual(client.records[runtime_id]["roleArn"], desired.role_arn)

    def test_failed_readback_blocks_even_after_update_response(self):
        for missing in ("metadata", "network"):
            with self.subTest(missing=missing):
                client, _, manager = self.setup_runtime(s3=missing == "network")
                client.ignore_metadata_update = missing == "metadata"
                client.ignore_network_update = missing == "network"
                with self.assertRaises(RecoveryRequired) as result:
                    manager.create(SPEC, "operation-readback")
                self.assertEqual(result.exception.phase, "reconcile")
                self.assertIn(result.exception.runtime_id, client.records)
                self.assertTrue(any(name == "update" for name, _ in client.requests))

    def test_retry_ambiguous_create_and_update_uses_same_tokens(self):
        client, _, manager = self.setup_runtime()
        client.after_failures = {"create": 1, "update": 1}
        runtime_id = manager.create(SPEC, "operation-012")
        self.assertFalse(manager.read(runtime_id, SPEC)["drift"])
        for op in ("create", "update"):
            tokens = [req["clientToken"] for name, req in client.requests if name == op]
            self.assertEqual(len(tokens), 2)
            self.assertEqual(len(set(tokens)), 1)
            self.assertEqual(len(tokens[0]), 64)
        self.assertEqual(len(client.records), 1)

    def test_retry_exhaustion_keeps_known_or_unknown_recovery_identity(self):
        client, _, manager = self.setup_runtime()
        client.failures["create"] = 3
        with self.assertRaises(RecoveryRequired) as result:
            manager.create(SPEC, "operation-013")
        self.assertIsNone(result.exception.runtime_id)
        self.assertEqual(len(result.exception.operation_token), 64)
        self.assertEqual(len([name for name, _ in client.requests if name == "create"]), 3)
        client.failures["create"] = 0
        client.failures["update"] = 3
        with self.assertRaises(RecoveryRequired) as result:
            manager.create(SPEC, "operation-014")
        self.assertEqual(result.exception.phase, "reconcile")
        self.assertIn(result.exception.runtime_id, client.records)

    def test_ready_poll_failure_and_timeout_preserve_runtime(self):
        for statuses in (["CREATE_FAILED"], ["CREATING", "CREATING", "CREATING"]):
            with self.subTest(statuses=statuses):
                client, _, manager = self.setup_runtime()
                client.status_sequences["finops_lab-abcdefghij"] = list(statuses)
                with self.assertRaises(RecoveryRequired) as result:
                    manager.create(SPEC, "operation-015")
                self.assertIn(result.exception.runtime_id, client.records)
                self.assertFalse(any(name == "update" for name, _ in client.requests))

    def test_delete_guard_identity_and_completion(self):
        client, guard, manager = self.setup_runtime()
        runtime_id = manager.create(SPEC, "operation-016")
        guard.active = False
        with self.assertRaises(RecoveryRequired):
            manager.delete(runtime_id, SPEC, "operation-017")
        self.assertIn(runtime_id, client.records)
        guard.active = True
        with self.assertRaises(RecoveryRequired):
            manager.delete(runtime_id, replace(SPEC, name="other"), "operation-018")
        self.assertIn(runtime_id, client.records)
        manager.delete(runtime_id, SPEC, "operation-019")
        self.assertNotIn(runtime_id, client.records)

    def test_delete_ambiguous_retry_and_timeout_fail_safe(self):
        client, _, manager = self.setup_runtime()
        runtime_id = manager.create(SPEC, "operation-020")
        client.after_failures["delete"] = 1
        manager.delete(runtime_id, SPEC, "operation-021")
        tokens = [req["clientToken"] for name, req in client.requests if name == "delete"]
        self.assertEqual(len(tokens), 2)
        self.assertEqual(tokens[0], tokens[1])
        client2, _, manager2 = self.setup_runtime()
        runtime_id2 = manager2.create(SPEC, "operation-022")
        client2.keep_on_delete = True
        with self.assertRaises(RecoveryRequired) as result:
            manager2.delete(runtime_id2, SPEC, "operation-023")
        self.assertEqual(result.exception.phase, "delete")
        self.assertIn(runtime_id2, client2.records)


if __name__ == "__main__":
    unittest.main()
