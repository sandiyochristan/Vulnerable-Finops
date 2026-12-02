import contextlib
import copy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import boto3
from botocore.config import Config
from botocore.stub import Stubber


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aws_evidence_collector import AwsEvidenceCollector, CollectionError, CollectionTarget, _permission, _route, main


ACCOUNT = "123456789012"
REGION = "us-east-1"
CALLER = "arn:aws:sts::123456789012:assumed-role/lab/session"
VPC = "vpc-12345678"
SUBNETS = ("subnet-11111111", "subnet-22222222")
GROUPS = ("sg-11111111", "sg-22222222")
RUNTIME = "finops_lab-abcdefghij"
ARN = f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/{RUNTIME}"
TARGET = CollectionTarget(ACCOUNT, CALLER, REGION, VPC, SUBNETS, GROUPS, RUNTIME)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECRET = "MUST_NOT_APPEAR_SECRET"
VPC_FILTER = [{"Name": "vpc-id", "Values": [VPC]}]
SUBNET_FILTER = VPC_FILTER + [{"Name": "subnet-id", "Values": list(SUBNETS)}]
GROUP_FILTER = VPC_FILTER + [{"Name": "group-id", "Values": list(GROUPS)}]


def params(filters, token=None):
    result = {"Filters": filters, "MaxResults": 100}
    if token is not None:
        result["NextToken"] = token
    return result


def vpc():
    return {"VpcId": VPC, "OwnerId": ACCOUNT, "State": "available", "CidrBlock": "10.0.0.0/16", "Tags": [{"Key": "private", "Value": SECRET}]}


def subnet(subnet_id):
    return {"SubnetId": subnet_id, "VpcId": VPC, "OwnerId": ACCOUNT, "State": "available", "AvailabilityZoneId": "use1-az1", "CidrBlock": "10.0.1.0/24", "MapPublicIpOnLaunch": False, "AssignIpv6AddressOnCreation": False, "Tags": [{"Key": "private", "Value": SECRET}]}


def group(group_id):
    return {"GroupId": group_id, "VpcId": VPC, "OwnerId": ACCOUNT, "GroupName": SECRET, "Description": SECRET,
            "IpPermissions": [], "IpPermissionsEgress": [{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
             "IpRanges": [{"CidrIp": "10.0.0.0/16", "Description": SECRET}], "Ipv6Ranges": [{"CidrIpv6": "::/0", "Description": SECRET}],
             "PrefixListIds": [], "UserIdGroupPairs": []}]}


def route_table(table_id, main=False, subnet_id=None):
    association = {"Main": main, "RouteTableId": table_id, "AssociationState": {"State": "associated"}}
    if subnet_id:
        association["SubnetId"] = subnet_id
    return {"RouteTableId": table_id, "VpcId": VPC, "OwnerId": ACCOUNT, "Associations": [association],
            "Routes": [{"DestinationCidrBlock": "10.0.0.0/16", "GatewayId": "local", "State": "active"},
                       {"DestinationIpv6CidrBlock": "::/0", "EgressOnlyInternetGatewayId": "eigw-12345678", "State": "active"}],
            "Tags": [{"Key": "private", "Value": SECRET}]}


def endpoint(endpoint_id, kind):
    return {"VpcEndpointId": endpoint_id, "VpcId": VPC, "OwnerId": ACCOUNT, "State": "available", "VpcEndpointType": kind,
            "ServiceName": f"com.amazonaws.{REGION}.{'s3' if kind == 'Gateway' else 'ecr.api'}",
            "SubnetIds": [] if kind == "Gateway" else list(SUBNETS), "RouteTableIds": ["rtb-11111111"] if kind == "Gateway" else [],
            "Groups": [] if kind == "Gateway" else [{"GroupId": GROUPS[0], "GroupName": SECRET}],
            "PrivateDnsEnabled": kind == "Interface", "PolicyDocument": SECRET, "Tags": [{"Key": "private", "Value": SECRET}]}


def runtime():
    return {"agentRuntimeId": RUNTIME, "agentRuntimeArn": ARN, "agentRuntimeName": "finops_lab", "agentRuntimeVersion": "1", "createdAt": NOW, "lastUpdatedAt": NOW,
            "roleArn": "arn:aws:iam::123456789012:role/lab-runtime", "status": "READY", "lifecycleConfiguration": {},
            "networkConfiguration": {"networkMode": "VPC", "networkModeConfig": {"subnets": list(SUBNETS), "securityGroups": list(GROUPS)}},
            "metadataConfiguration": {"requireMMDSV2": True}, "environmentVariables": {"SENSITIVE": SECRET}}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 1})
        session = boto3.Session(region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake")
        self.sts, self.ec2, self.agent = [session.client(name, config=config) for name in ("sts", "ec2", "bedrock-agentcore-control")]
        self.sts_stub, self.ec2_stub, self.agent_stub = [Stubber(client) for client in (self.sts, self.ec2, self.agent)]
        for stub in (self.sts_stub, self.ec2_stub, self.agent_stub):
            stub.activate()
            self.addCleanup(stub.deactivate)
        sleep_patch = patch("aws_evidence_collector.time.sleep", return_value=None)
        sleep_patch.start()
        self.addCleanup(sleep_patch.stop)
        self.collector = AwsEvidenceCollector(self.sts, self.ec2, self.agent)

    def identity(self, account=ACCOUNT, caller=CALLER):
        self.sts_stub.add_response("get_caller_identity", {"Account": account, "Arn": caller, "UserId": "hidden-user-id"}, {})

    def queue_full(self, *, vpc_override=None, subnet_override=None, group_override=None, routes_override=None, endpoint_override=None, runtime_override=None, final_caller=CALLER):
        self.identity()
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [], "NextToken": "vpc-page"}, params(VPC_FILTER))
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [vpc_override or vpc()]}, params(VPC_FILTER, "vpc-page"))
        self.ec2_stub.add_response("describe_subnets", {"Subnets": [subnet_override or subnet(SUBNETS[0])], "NextToken": "subnet-page"}, params(SUBNET_FILTER))
        self.ec2_stub.add_response("describe_subnets", {"Subnets": [subnet(SUBNETS[1])]}, params(SUBNET_FILTER, "subnet-page"))
        self.ec2_stub.add_response("describe_security_groups", {"SecurityGroups": [group_override or group(GROUPS[0])], "NextToken": "sg-page"}, params(GROUP_FILTER))
        self.ec2_stub.add_response("describe_security_groups", {"SecurityGroups": [group(GROUPS[1])]}, params(GROUP_FILTER, "sg-page"))
        self.ec2_stub.add_response("describe_route_tables", {"RouteTables": [routes_override or route_table("rtb-11111111", main=True)], "NextToken": "rt-page"}, params(VPC_FILTER))
        self.ec2_stub.add_response("describe_route_tables", {"RouteTables": [route_table("rtb-22222222", subnet_id=SUBNETS[0])]}, params(VPC_FILTER, "rt-page"))
        self.ec2_stub.add_response("describe_vpc_endpoints", {"VpcEndpoints": [endpoint_override or endpoint("vpce-11111111", "Interface")], "NextToken": "ep-page"}, params(VPC_FILTER))
        self.ec2_stub.add_response("describe_vpc_endpoints", {"VpcEndpoints": [endpoint("vpce-22222222", "Gateway")]}, params(VPC_FILTER, "ep-page"))
        self.agent_stub.add_response("get_agent_runtime", runtime_override or runtime(), {"agentRuntimeId": RUNTIME})
        self.identity(caller=final_caller)

    def test_pagination_mapping_sanitization_and_unknowns(self):
        self.queue_full()
        with patch.object(self.ec2, "create_vpc") as mutation:
            result = self.collector.collect(TARGET)
            mutation.assert_not_called()
        self.assertEqual(result["collection_status"], "READS_RETURNED_NONATOMIC")
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["isolation_verified"])
        self.assertFalse(result["invocation_deny_verified"])
        self.assertEqual(len(result["subnets"]), 2)
        self.assertEqual(len(result["security_groups"]), 2)
        self.assertEqual(len(result["route_tables"]), 2)
        self.assertEqual(len(result["vpc_endpoints"]), 2)
        self.assertEqual(result["subnet_route_tables"], [
            {"subnet_id": SUBNETS[0], "route_table_id": "rtb-22222222", "association": "explicit"},
            {"subnet_id": SUBNETS[1], "route_table_id": "rtb-11111111", "association": "main_implicit"},
        ])
        self.assertIsNone(result["runtime"]["managed_s3"])
        self.assertTrue(result["runtime"]["mmdsv2"])
        self.assertTrue(result["runtime"]["additional_runtime_configuration_present"])
        self.assertIsNone(result["route_tables"][0]["propagating_gateways_present"])
        self.assertIn("ipv6_end_to_end_paths", result["unverified_controls"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn("hidden-user-id", json.dumps(result))
        self.assertNotIn("PolicyDocument", json.dumps(result))
        self.assertNotIn(CALLER, json.dumps(result))
        for stub in (self.sts_stub, self.ec2_stub, self.agent_stub):
            stub.assert_no_pending_responses()

    def test_unknown_endpoint_service_is_redacted_and_not_assumed_safe(self):
        unknown = endpoint("vpce-11111111", "Interface")
        unknown["ServiceName"] = SECRET
        self.queue_full(endpoint_override=unknown)
        result = self.collector.collect(TARGET)
        item = result["vpc_endpoints"][0]
        self.assertIsNone(item["service_name"])
        self.assertTrue(item["unrecognized_service_present"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_absent_security_rules_remain_unknown(self):
        unknown = group(GROUPS[0])
        unknown.pop("IpPermissionsEgress")
        self.queue_full(group_override=unknown)
        result = self.collector.collect(TARGET)
        self.assertIsNone(result["security_groups"][0]["egress_rules"])

    def test_invalid_targets_produce_no_aws_calls(self):
        invalid = [CollectionTarget("x", CALLER, REGION, VPC, SUBNETS, GROUPS, RUNTIME),
                   CollectionTarget(ACCOUNT, CALLER, REGION, VPC, (), GROUPS, RUNTIME),
                   CollectionTarget(ACCOUNT, CALLER, REGION, VPC, list(SUBNETS), GROUPS, RUNTIME),
                   CollectionTarget(ACCOUNT, CALLER, REGION, VPC, SUBNETS, GROUPS, "bad"),
                   CollectionTarget(ACCOUNT, "arn:aws:sts::123456789012:assumed-role/*", REGION, VPC, SUBNETS, GROUPS, RUNTIME)]
        for target in invalid:
            with self.subTest(target=target), self.assertRaises(CollectionError) as error:
                self.collector.collect(target)
            self.assertEqual(error.exception.code, "INVALID_TARGET")
        for stub in (self.sts_stub, self.ec2_stub, self.agent_stub):
            stub.assert_no_pending_responses()

    def test_invalid_cli_target_stops_before_session_creation(self):
        args = ["collector", "--account-id", "bad", "--caller-arn", CALLER, "--region", REGION,
                "--vpc-id", VPC, "--subnet-id", SUBNETS[0], "--security-group-id", GROUPS[0], "--runtime-id", RUNTIME]
        stream = io.StringIO()
        with patch.object(sys, "argv", args), patch("boto3.Session") as session, contextlib.redirect_stdout(stream):
            self.assertEqual(main(), 2)
        session.assert_not_called()
        self.assertEqual(json.loads(stream.getvalue())["error"], "INVALID_TARGET")
        self.assertNotIn(CALLER, stream.getvalue())

    def test_wrong_caller_stops_before_network_reads(self):
        self.identity(account="999999999999")
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "CALLER_MISMATCH")
        self.ec2_stub.assert_no_pending_responses()
        self.agent_stub.assert_no_pending_responses()

    def test_final_caller_change_discards_snapshot(self):
        self.queue_full(final_caller="arn:aws:sts::123456789012:assumed-role/other/session")
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "CALLER_MISMATCH")
        for stub in (self.sts_stub, self.ec2_stub, self.agent_stub):
            stub.assert_no_pending_responses()

    def test_mismatched_region_endpoint_and_credentials_stop_before_reads(self):
        bad_region = CollectionTarget(ACCOUNT, CALLER, "us-west-2", VPC, SUBNETS, GROUPS, RUNTIME)
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(bad_region)
        self.assertEqual(error.exception.code, "CLIENT_CONFIGURATION_UNVERIFIED")
        config = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1})
        other_session = boto3.Session(region_name=REGION, aws_access_key_id="other", aws_secret_access_key="other")
        other = other_session.client("ec2", config=config)
        collector = AwsEvidenceCollector(self.sts, other, self.agent)
        with self.assertRaises(CollectionError) as error:
            collector.collect(TARGET)
        self.assertEqual(error.exception.code, "CLIENT_CREDENTIAL_PROVIDER_MISMATCH")
        custom = other_session.client("ec2", config=config, endpoint_url="https://example.invalid")
        with self.assertRaises(CollectionError) as error:
            AwsEvidenceCollector(self.sts, custom, self.agent).collect(TARGET)
        self.assertEqual(error.exception.code, "CLIENT_CONFIGURATION_UNVERIFIED")

    def test_duplicate_page_token_is_rejected(self):
        self.identity()
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [], "NextToken": "repeat"}, params(VPC_FILTER))
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [], "NextToken": "repeat"}, params(VPC_FILTER, "repeat"))
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "PAGINATION_INCONSISTENT")

    def test_page_limit_rejects_truncated_inventory(self):
        self.identity()
        token = None
        for index in range(20):
            next_token = f"page-{index}"
            self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [], "NextToken": next_token}, params(VPC_FILTER, token))
            token = next_token
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "PAGINATION_LIMIT")
        self.ec2_stub.assert_no_pending_responses()

    def test_paginated_duplicate_resource_is_rejected(self):
        self.identity()
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [vpc()], "NextToken": "repeat"}, params(VPC_FILTER))
        self.ec2_stub.add_response("describe_vpcs", {"Vpcs": [vpc()]}, params(VPC_FILTER, "repeat"))
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "INCONSISTENT_RESOURCES")

    def test_transient_throttling_retries_without_losing_pages(self):
        self.ec2_stub.add_client_error("describe_vpcs", service_error_code="RequestLimitExceeded", http_status_code=503, expected_params=params(VPC_FILTER))
        self.queue_full()
        result = self.collector.collect(TARGET)
        self.assertEqual(result["collection_status"], "READS_RETURNED_NONATOMIC")
        self.assertEqual(len(result["vpc_endpoints"]), 2)
        self.ec2_stub.assert_no_pending_responses()

    def test_throttling_retries_and_permission_failures_are_sanitized(self):
        self.sts_stub.add_client_error("get_caller_identity", service_error_code="ThrottlingException", http_status_code=429, expected_params={})
        self.sts_stub.add_client_error("get_caller_identity", service_error_code="ThrottlingException", http_status_code=429, expected_params={})
        self.sts_stub.add_client_error("get_caller_identity", service_error_code="ThrottlingException", http_status_code=429, expected_params={})
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "AWS_READ_RETRIES_EXHAUSTED")
        self.sts_stub.add_client_error("get_caller_identity", service_error_code="AccessDenied", service_message=SECRET, http_status_code=403, expected_params={})
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "AWS_READ_FAILED")
        self.assertNotIn(SECRET, str(error.exception))

    def test_unexpected_client_error_is_redacted(self):
        self.identity()
        with patch.object(self.ec2, "describe_vpcs", side_effect=RuntimeError(SECRET)):
            with self.assertRaises(CollectionError) as error:
                self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "UNEXPECTED_FAILURE")
        self.assertNotIn(SECRET, str(error.exception))

    def test_inconsistent_resources_and_route_associations_are_rejected(self):
        bad = vpc()
        bad["OwnerId"] = "999999999999"
        self.queue_full(vpc_override=bad)
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "INCONSISTENT_RESOURCES")
        bad_routes = {"rtb-11111111": route_table("rtb-11111111", main=True), "rtb-22222222": route_table("rtb-22222222", main=True)}
        with self.assertRaises(CollectionError) as error:
            self.collector._routes(bad_routes, SUBNETS)
        self.assertEqual(error.exception.code, "ROUTE_ASSOCIATION_UNRESOLVED")

    def test_unmodeled_route_and_rule_values_are_not_exposed(self):
        route = _route({"DestinationCidrBlock": "10.0.0.0/16", "GatewayId": "local", "IgwFirewall": SECRET})
        self.assertTrue(route["additional_fields_present"])
        self.assertNotIn(SECRET, json.dumps(route))
        rule = _permission({"IpProtocol": "tcp", "IpRanges": [{"CidrIp": "10.0.0.0/16", "Extra": SECRET}]})
        self.assertTrue(rule["additional_fields_present"])
        self.assertNotIn(SECRET, json.dumps(rule))
        ambiguous = _route({"GatewayId": "local"})
        self.assertTrue(ambiguous["additional_fields_present"])
        with self.assertRaises(CollectionError) as error:
            _permission({"IpProtocol": "tcp", "IpRanges": [{"CidrIp": "10.0.0.1"}]})
        self.assertEqual(error.exception.code, "MALFORMED_RESPONSE")

    def test_endpoint_owner_mismatch_rejects_collection(self):
        bad = endpoint("vpce-11111111", "Interface")
        bad["OwnerId"] = "999999999999"
        self.queue_full(endpoint_override=bad)
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "INCONSISTENT_RESOURCES")
        self.assertNotIn(SECRET, str(error.exception))

    def test_unresolved_route_association_is_not_defaulted(self):
        broken = route_table("rtb-11111111", main=True)
        broken["Associations"][0].pop("AssociationState")
        with self.assertRaises(CollectionError) as error:
            self.collector._routes({"rtb-11111111": broken}, SUBNETS)
        self.assertEqual(error.exception.code, "ROUTE_ASSOCIATION_UNRESOLVED")

    def test_runtime_scope_mismatch_and_ambiguous_metadata(self):
        wrong = runtime()
        wrong["networkConfiguration"]["networkModeConfig"]["securityGroups"] = ["sg-99999999"]
        self.queue_full(runtime_override=wrong)
        with self.assertRaises(CollectionError) as error:
            self.collector.collect(TARGET)
        self.assertEqual(error.exception.code, "INCONSISTENT_RESOURCES")
        missing = runtime()
        missing.pop("metadataConfiguration")
        result = self.collector._runtime(missing, TARGET)
        self.assertIsNone(result["mmdsv2"])
        self.assertIsNone(result["managed_s3"])

    def test_mutating_operation_is_never_dispatched(self):
        with patch.object(self.ec2, "create_vpc") as mutation:
            with self.assertRaises(CollectionError) as error:
                self.collector._call("ec2", "create_vpc", CidrBlock="10.0.0.0/16")
            self.assertEqual(error.exception.code, "OPERATION_NOT_READ_ONLY")
            mutation.assert_not_called()
        with patch.object(self.agent, "delete_agent_runtime") as mutation:
            with self.assertRaises(CollectionError):
                self.collector._call("bedrock-agentcore-control", "delete_agent_runtime", agentRuntimeId=RUNTIME)
            mutation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
