#!/usr/bin/env python3
"""Explicit, read-only AWS inventory. Output never authorizes deployment."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
import re
import sys
import time

from botocore.exceptions import (
    BotoCoreError, ClientError, ConnectTimeoutError, ConnectionClosedError,
    EndpointConnectionError, ReadTimeoutError,
)


MAX_PAGES = 20
MAX_ATTEMPTS = 3
PAGE_SIZE = 100
READ_OPERATIONS = {
    "sts": frozenset({"get_caller_identity"}),
    "ec2": frozenset({"describe_vpcs", "describe_subnets", "describe_security_groups", "describe_route_tables", "describe_vpc_endpoints"}),
    "bedrock-agentcore-control": frozenset({"get_agent_runtime"}),
}
RETRYABLE_CODES = frozenset({"Throttling", "ThrottlingException", "RequestLimitExceeded", "InternalError", "InternalServerError", "InternalServerException", "ServiceUnavailableException"})
RETRYABLE_TRANSPORT = (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError, ConnectionClosedError)
UNVERIFIED = [
    "account_dedication", "iam_identity_session_boundary_resource_scp_rcp_and_endpoint_policy_effects",
    "account_wide_invocation_denial", "vpc_endpoint_policy_content", "private_dns_behavior",
    "security_group_effective_semantics_and_network_acls", "ipv4_end_to_end_paths", "ipv6_end_to_end_paths",
    "route_propagation_and_endpoint_reachability", "transitive_peering_transit_vpn_and_firewall_paths",
    "data_plane_reachability_and_all_egress", "service_managed_s3_rollout_cohort",
    "runtime_image_provenance", "runtime_role_permissions_and_credentials", "employee_identity_and_backend_authorization",
    "identity_stability_between_checks_and_account_dedication",
]


class CollectionError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _id(value, prefix):
    return isinstance(value, str) and bool(re.fullmatch(re.escape(prefix) + r"-(?:[0-9a-f]{8}|[0-9a-f]{17})", value))


def _ids(values, prefix):
    return isinstance(values, tuple) and 1 <= len(values) <= 16 and all(_id(x, prefix) for x in values) and len(set(values)) == len(values)


def _caller(value, account):
    if not isinstance(value, str):
        return False
    sts = f"arn:aws:sts::{account}:assumed-role/"
    if value.startswith(sts):
        return bool(re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}/[A-Za-z0-9+=,.@_-]{2,64}", value[len(sts):]))
    for service, kind in (("iam", "user"), ("sts", "federated-user")):
        prefix = f"arn:aws:{service}::{account}:{kind}/"
        if value.startswith(prefix):
            return bool(re.fullmatch(r"[A-Za-z0-9+=,.@_-]+(?:/[A-Za-z0-9+=,.@_-]+)*", value[len(prefix):]))
    return False


@dataclass(frozen=True)
class CollectionTarget:
    account_id: str
    caller_arn: str
    region: str
    vpc_id: str
    subnet_ids: tuple[str, ...]
    security_group_ids: tuple[str, ...]
    runtime_id: str

    def validate(self):
        if not isinstance(self.account_id, str) or not re.fullmatch(r"[0-9]{12}", self.account_id) or not _caller(self.caller_arn, self.account_id):
            raise CollectionError("INVALID_TARGET")
        if not isinstance(self.region, str) or not re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]+", self.region) or not _id(self.vpc_id, "vpc") or not _ids(self.subnet_ids, "subnet") or not _ids(self.security_group_ids, "sg"):
            raise CollectionError("INVALID_TARGET")
        if not isinstance(self.runtime_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}-[A-Za-z0-9]{10}", self.runtime_id):
            raise CollectionError("INVALID_TARGET")


def _cidr(value, version):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or "/" not in value or ipaddress.ip_network(value, strict=False).version != version:
            raise ValueError()
    except ValueError:
        raise CollectionError("MALFORMED_RESPONSE") from None
    return value


def _optional_bool(value):
    if value is not None and type(value) is not bool:
        raise CollectionError("MALFORMED_RESPONSE")
    return value


def _optional_id(value, prefix):
    if value is None:
        return None
    if not _id(value, prefix):
        raise CollectionError("MALFORMED_RESPONSE")
    return value


def _optional_ids(value, prefix):
    if value is None:
        return None
    if not isinstance(value, list) or not all(_id(x, prefix) for x in value) or len(set(value)) != len(value):
        raise CollectionError("MALFORMED_RESPONSE")
    return sorted(value)


def _enumeration(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def _index(items, key, prefix):
    result = {}
    for item in items:
        if not isinstance(item, dict) or not _id(item.get(key), prefix) or item[key] in result:
            raise CollectionError("INCONSISTENT_RESOURCES")
        result[item[key]] = item
    return result


def _permission(item):
    if not isinstance(item, dict):
        raise CollectionError("MALFORMED_RESPONSE")
    protocol = item.get("IpProtocol")
    if not isinstance(protocol, str) or not (protocol in {"-1", "tcp", "udp", "icmp", "icmpv6"} or (re.fullmatch(r"[0-9]{1,3}", protocol) and int(protocol) <= 255)):
        raise CollectionError("MALFORMED_RESPONSE")
    result = {"protocol": protocol, "from_port": item.get("FromPort"), "to_port": item.get("ToPort")}
    nested_unknown = False
    if any(value is not None and (type(value) is not int or value < -1 or value > 65535) for value in (result["from_port"], result["to_port"])):
        raise CollectionError("MALFORMED_RESPONSE")
    for source, target, field, version in (("IpRanges", "ipv4_cidrs", "CidrIp", 4), ("Ipv6Ranges", "ipv6_cidrs", "CidrIpv6", 6)):
        entries = item.get(source)
        if entries is None:
            result[target] = None
        elif isinstance(entries, list) and all(isinstance(x, dict) and isinstance(x.get(field), str) for x in entries):
            result[target] = sorted(_cidr(x[field], version) for x in entries)
            nested_unknown = nested_unknown or any(set(x) - {field, "Description"} for x in entries)
        else:
            raise CollectionError("MALFORMED_RESPONSE")
    entries = item.get("PrefixListIds")
    if entries is None:
        result["prefix_list_ids"] = None
    elif isinstance(entries, list) and all(isinstance(x, dict) and _id(x.get("PrefixListId"), "pl") for x in entries):
        result["prefix_list_ids"] = sorted(x["PrefixListId"] for x in entries)
        nested_unknown = nested_unknown or any(set(x) - {"PrefixListId", "Description"} for x in entries)
    else:
        raise CollectionError("MALFORMED_RESPONSE")
    entries = item.get("UserIdGroupPairs")
    if entries is None:
        result["referenced_groups"] = None
    elif isinstance(entries, list) and all(isinstance(x, dict) for x in entries):
        if any(x.get("UserId") is not None and (not isinstance(x["UserId"], str) or not re.fullmatch(r"[0-9]{12}", x["UserId"])) for x in entries):
            raise CollectionError("MALFORMED_RESPONSE")
        result["referenced_groups"] = [{"group_id": _optional_id(x.get("GroupId"), "sg"), "vpc_id": _optional_id(x.get("VpcId"), "vpc"), "account_id": x.get("UserId"), "additional_fields_present": bool(set(x) - {"GroupId", "VpcId", "UserId", "Description"})} for x in entries]
    else:
        raise CollectionError("MALFORMED_RESPONSE")
    result["additional_fields_present"] = nested_unknown or bool(set(item) - {"IpProtocol", "FromPort", "ToPort", "IpRanges", "Ipv6Ranges", "PrefixListIds", "UserIdGroupPairs"})
    return result


def _rules(group, name):
    entries = group.get(name)
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise CollectionError("MALFORMED_RESPONSE")
    return [_permission(x) for x in entries]


def _route(route):
    if not isinstance(route, dict):
        raise CollectionError("MALFORMED_RESPONSE")
    result = {"ipv4_destination": _cidr(route.get("DestinationCidrBlock"), 4),
              "ipv6_destination": _cidr(route.get("DestinationIpv6CidrBlock"), 6),
              "prefix_list_id": _optional_id(route.get("DestinationPrefixListId"), "pl"),
              "state": _enumeration(route.get("State"), {"active", "blackhole"}),
              "origin": _enumeration(route.get("Origin"), {"CreateRouteTable", "CreateRoute", "EnableVgwRoutePropagation"})}
    target_keys = {"GatewayId": ("gateway", None), "NatGatewayId": ("nat_gateway", "nat"),
                   "TransitGatewayId": ("transit_gateway", "tgw"), "VpcPeeringConnectionId": ("vpc_peering", "pcx"),
                   "NetworkInterfaceId": ("network_interface", "eni"), "InstanceId": ("instance", "i"),
                   "EgressOnlyInternetGatewayId": ("egress_only_gateway", "eigw"), "LocalGatewayId": ("local_gateway", "lgw"),
                   "CarrierGatewayId": ("carrier_gateway", "cagw")}
    result["targets"] = []
    unknown = False
    for key, (kind, prefix) in target_keys.items():
        value = route.get(key)
        if value is None:
            continue
        if key == "GatewayId":
            valid = value == "local" or any(_id(value, p) for p in ("igw", "vgw", "vpce"))
        else:
            valid = _id(value, prefix)
        if valid:
            result["targets"].append({"type": kind, "id": value})
        else:
            unknown = True
    known = set(target_keys) | {"DestinationCidrBlock", "DestinationIpv6CidrBlock", "DestinationPrefixListId", "State", "Origin"}
    destinations = (result["ipv4_destination"], result["ipv6_destination"], result["prefix_list_id"])
    result["additional_fields_present"] = unknown or bool(set(route) - known) or not result["targets"] or sum(value is not None for value in destinations) != 1
    return result


class AwsEvidenceCollector:
    """Collect explicit reads; never evaluates authorization or isolation."""

    def __init__(self, sts, ec2, agentcore):
        self._clients = {"sts": sts, "ec2": ec2, "bedrock-agentcore-control": agentcore}

    def _check_clients(self, region):
        credentials = []
        for service, client in self._clients.items():
            try:
                meta = client.meta
                retries = meta.config.retries or {}
                valid = (meta.service_model.service_name == service and meta.region_name == region and
                         meta.endpoint_url == f"https://{service}.{region}.amazonaws.com" and
                         retries.get("total_max_attempts") == 1 and
                         0 < meta.config.connect_timeout <= 5 and 0 < meta.config.read_timeout <= 10)
            except (AttributeError, TypeError):
                valid = False
            if not valid:
                raise CollectionError("CLIENT_CONFIGURATION_UNVERIFIED")
            try:
                credentials.append(client._request_signer._credentials)
            except AttributeError:
                raise CollectionError("CLIENT_CONFIGURATION_UNVERIFIED") from None
        if credentials[0] is None or any(item is not credentials[0] for item in credentials[1:]):
            raise CollectionError("CLIENT_CREDENTIAL_PROVIDER_MISMATCH")

    def _call(self, service, method, **kwargs):
        if service not in READ_OPERATIONS or method not in READ_OPERATIONS[service]:
            raise CollectionError("OPERATION_NOT_READ_ONLY")
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = getattr(self._clients[service], method)(**kwargs)
                if not isinstance(response, dict):
                    raise CollectionError("MALFORMED_RESPONSE")
                return response
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code not in RETRYABLE_CODES:
                    raise CollectionError("AWS_READ_FAILED") from None
            except RETRYABLE_TRANSPORT:
                pass
            except BotoCoreError:
                raise CollectionError("AWS_READ_FAILED") from None
            if attempt + 1 < MAX_ATTEMPTS:
                time.sleep(0.2 * (attempt + 1))
        raise CollectionError("AWS_READ_RETRIES_EXHAUSTED")

    def _pages(self, method, key, filters):
        seen, items, token = set(), [], None
        for _ in range(MAX_PAGES):
            request = {"Filters": filters, "MaxResults": PAGE_SIZE}
            if token is not None:
                request["NextToken"] = token
            response = self._call("ec2", method, **request)
            page = response.get(key)
            if not isinstance(page, list):
                raise CollectionError("MALFORMED_RESPONSE")
            items.extend(page)
            token = response.get("NextToken")
            if token is None or token == "":
                return items
            if not isinstance(token, str) or len(token) > 4096 or token in seen:
                raise CollectionError("PAGINATION_INCONSISTENT")
            seen.add(token)
        raise CollectionError("PAGINATION_LIMIT")

    def collect(self, target):
        try:
            return self._collect(target)
        except CollectionError:
            raise
        except Exception:
            raise CollectionError("UNEXPECTED_FAILURE") from None

    def _collect(self, target):
        if type(target) is not CollectionTarget:
            raise CollectionError("INVALID_TARGET")
        target.validate()
        self._check_clients(target.region)
        started = datetime.now(timezone.utc).isoformat()
        identity = self._call("sts", "get_caller_identity")
        if identity.get("Account") != target.account_id or identity.get("Arn") != target.caller_arn:
            raise CollectionError("CALLER_MISMATCH")
        vpc_filter = [{"Name": "vpc-id", "Values": [target.vpc_id]}]
        vpcs = _index(self._pages("describe_vpcs", "Vpcs", vpc_filter), "VpcId", "vpc")
        if set(vpcs) != {target.vpc_id} or vpcs[target.vpc_id].get("OwnerId") != target.account_id:
            raise CollectionError("INCONSISTENT_RESOURCES")
        vpc = vpcs[target.vpc_id]
        subnet_filters = vpc_filter + [{"Name": "subnet-id", "Values": list(target.subnet_ids)}]
        subnets = _index(self._pages("describe_subnets", "Subnets", subnet_filters), "SubnetId", "subnet")
        group_filters = vpc_filter + [{"Name": "group-id", "Values": list(target.security_group_ids)}]
        groups = _index(self._pages("describe_security_groups", "SecurityGroups", group_filters), "GroupId", "sg")
        if set(subnets) != set(target.subnet_ids) or set(groups) != set(target.security_group_ids):
            raise CollectionError("INCONSISTENT_RESOURCES")
        if any(x.get("VpcId") != target.vpc_id or x.get("OwnerId") != target.account_id for x in list(subnets.values()) + list(groups.values())):
            raise CollectionError("INCONSISTENT_RESOURCES")
        route_tables = _index(self._pages("describe_route_tables", "RouteTables", vpc_filter), "RouteTableId", "rtb")
        if any(x.get("VpcId") != target.vpc_id or x.get("OwnerId") != target.account_id for x in route_tables.values()):
            raise CollectionError("INCONSISTENT_RESOURCES")
        routes, associations = self._routes(route_tables, target.subnet_ids)
        endpoints = _index(self._pages("describe_vpc_endpoints", "VpcEndpoints", vpc_filter), "VpcEndpointId", "vpce")
        if any(x.get("VpcId") != target.vpc_id or (x.get("OwnerId") is not None and x.get("OwnerId") != target.account_id) for x in endpoints.values()):
            raise CollectionError("INCONSISTENT_RESOURCES")
        runtime = self._call("bedrock-agentcore-control", "get_agent_runtime", agentRuntimeId=target.runtime_id)
        runtime_output = self._runtime(runtime, target)
        final_identity = self._call("sts", "get_caller_identity")
        if final_identity.get("Account") != target.account_id or final_identity.get("Arn") != target.caller_arn:
            raise CollectionError("CALLER_MISMATCH")
        completed = datetime.now(timezone.utc).isoformat()
        return {
            "schema_version": 1, "collection_status": "READS_RETURNED_NONATOMIC",
            "deployment_authorized": False, "isolation_verified": False, "invocation_deny_verified": False,
            "caller_account_and_arn_match": True, "caller_arn_sha256": hashlib.sha256(target.caller_arn.encode()).hexdigest(),
            "started_at": started, "completed_at": completed,
            "target": {"account_id": target.account_id, "region": target.region, "vpc_id": target.vpc_id, "runtime_id": target.runtime_id},
            "vpc": {"vpc_id": target.vpc_id, "state": _enumeration(vpc.get("State"), {"pending", "available"}), "ipv4_cidr": _cidr(vpc.get("CidrBlock"), 4)},
            "subnets": [self._subnet(subnets[x]) for x in sorted(subnets)],
            "security_groups": [{"group_id": x, "ingress_rules": _rules(groups[x], "IpPermissions"), "egress_rules": _rules(groups[x], "IpPermissionsEgress")} for x in sorted(groups)],
            "route_tables": routes, "subnet_route_tables": associations,
            "vpc_endpoints": [self._endpoint(endpoints[x], target.region) for x in sorted(endpoints)],
            "runtime": runtime_output, "unverified_controls": list(UNVERIFIED),
        }

    def _routes(self, route_tables, requested_subnets):
        main, explicit, output = [], {}, []
        requested = set(requested_subnets)
        for rtb_id, item in sorted(route_tables.items()):
            associations = item.get("Associations")
            if not isinstance(associations, list):
                raise CollectionError("ROUTE_ASSOCIATION_UNRESOLVED")
            gateway_association = False
            for association in associations:
                if not isinstance(association, dict) or type(association.get("Main")) is not bool or not isinstance(association.get("AssociationState"), dict) or association["AssociationState"].get("State") != "associated":
                    raise CollectionError("ROUTE_ASSOCIATION_UNRESOLVED")
                if association["Main"]:
                    main.append(rtb_id)
                subnet = association.get("SubnetId")
                if subnet is not None and not _id(subnet, "subnet"):
                    raise CollectionError("ROUTE_ASSOCIATION_UNRESOLVED")
                if subnet in requested:
                    if subnet in explicit:
                        raise CollectionError("ROUTE_ASSOCIATION_UNRESOLVED")
                    explicit[subnet] = rtb_id
                if association.get("GatewayId") is not None:
                    gateway_association = True
            entries = item.get("Routes")
            if entries is not None and not isinstance(entries, list):
                raise CollectionError("MALFORMED_RESPONSE")
            propagating = item.get("PropagatingVgws")
            if propagating is not None and not isinstance(propagating, list):
                raise CollectionError("MALFORMED_RESPONSE")
            output.append({"route_table_id": rtb_id, "routes": None if entries is None else [_route(x) for x in entries], "gateway_association_present": gateway_association, "propagating_gateways_present": None if propagating is None else bool(propagating)})
        if len(main) != 1:
            raise CollectionError("ROUTE_ASSOCIATION_UNRESOLVED")
        mapping = [{"subnet_id": x, "route_table_id": explicit.get(x, main[0]), "association": "explicit" if x in explicit else "main_implicit"} for x in sorted(requested)]
        return output, mapping

    def _subnet(self, subnet):
        az = subnet.get("AvailabilityZoneId")
        if az is not None and (not isinstance(az, str) or not re.fullmatch(r"[a-z0-9-]{4,32}", az)):
            raise CollectionError("MALFORMED_RESPONSE")
        return {"subnet_id": subnet["SubnetId"], "availability_zone_id": az, "state": _enumeration(subnet.get("State"), {"pending", "available", "unavailable"}), "ipv4_cidr": _cidr(subnet.get("CidrBlock"), 4), "map_public_ip_on_launch": _optional_bool(subnet.get("MapPublicIpOnLaunch")), "assign_ipv6_on_creation": _optional_bool(subnet.get("AssignIpv6AddressOnCreation"))}

    def _endpoint(self, endpoint, region):
        name = endpoint.get("ServiceName")
        if name is not None and (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,256}", name)):
            raise CollectionError("MALFORMED_RESPONSE")
        known_services = {f"com.amazonaws.{region}.{service}" for service in ("ecr.api", "ecr.dkr", "s3", "logs", "bedrock-agentcore", "bedrock-agentcore-control")}
        unrecognized = None if name is None else name not in known_services
        safe_name = None if unrecognized else name
        groups = endpoint.get("Groups")
        if groups is not None and (not isinstance(groups, list) or not all(isinstance(x, dict) and _id(x.get("GroupId"), "sg") for x in groups) or len({x["GroupId"] for x in groups}) != len(groups)):
            raise CollectionError("MALFORMED_RESPONSE")
        return {"endpoint_id": endpoint["VpcEndpointId"], "service_name": safe_name, "unrecognized_service_present": unrecognized, "type": _enumeration(endpoint.get("VpcEndpointType"), {"Interface", "Gateway", "GatewayLoadBalancer", "Resource", "ServiceNetwork"}), "state": _enumeration(endpoint.get("State"), {"pendingAcceptance", "pending", "available", "deleting", "deleted", "rejected", "failed", "expired", "partial"}), "private_dns_enabled": _optional_bool(endpoint.get("PrivateDnsEnabled")), "subnet_ids": _optional_ids(endpoint.get("SubnetIds"), "subnet"), "route_table_ids": _optional_ids(endpoint.get("RouteTableIds"), "rtb"), "group_ids": None if groups is None else sorted(x["GroupId"] for x in groups), "owner_account_known": isinstance(endpoint.get("OwnerId"), str), "policy_collected": False}

    def _runtime(self, runtime, target):
        expected_arn = f"arn:aws:bedrock-agentcore:{target.region}:{target.account_id}:runtime/{target.runtime_id}"
        if runtime.get("agentRuntimeId") != target.runtime_id or runtime.get("agentRuntimeArn") != expected_arn or runtime.get("agentRuntimeName") != target.runtime_id.rsplit("-", 1)[0]:
            raise CollectionError("INCONSISTENT_RESOURCES")
        role = runtime.get("roleArn")
        role_prefix = f"arn:aws:iam::{target.account_id}:role/"
        if not isinstance(role, str) or not role.startswith(role_prefix) or not re.fullmatch(r"[A-Za-z0-9+=,.@_/-]+", role[len(role_prefix):]):
            raise CollectionError("INCONSISTENT_RESOURCES")
        network = runtime.get("networkConfiguration")
        if not isinstance(network, dict) or network.get("networkMode") != "VPC" or not isinstance(network.get("networkModeConfig"), dict):
            raise CollectionError("INCONSISTENT_RESOURCES")
        mode = network["networkModeConfig"]
        subnets = _optional_ids(mode.get("subnets"), "subnet")
        groups = _optional_ids(mode.get("securityGroups"), "sg")
        if subnets != sorted(target.subnet_ids) or groups != sorted(target.security_group_ids):
            raise CollectionError("INCONSISTENT_RESOURCES")
        metadata = runtime.get("metadataConfiguration")
        if metadata is not None and not isinstance(metadata, dict):
            raise CollectionError("MALFORMED_RESPONSE")
        additional_network = bool(set(network) - {"networkMode", "networkModeConfig"} or set(mode) - {"subnets", "securityGroups", "requireServiceS3Endpoint"})
        additional_runtime = any(runtime.get(key) not in (None, [], {}, "") for key in ("authorizerConfiguration", "environmentVariables", "filesystemConfigurations", "hooksConfiguration", "allowedPorts", "requestHeaderConfiguration", "resourceConfigurations", "capacityProviderConfiguration"))
        return {"runtime_id": target.runtime_id, "arn": expected_arn, "role_arn_sha256": hashlib.sha256(role.encode()).hexdigest(), "status": _enumeration(runtime.get("status"), {"CREATING", "CREATE_FAILED", "UPDATING", "UPDATE_FAILED", "READY", "DELETING", "DELETE_FAILED"}), "quarantine_status": _enumeration(runtime.get("quarantineStatus"), {"QUARANTINING", "QUARANTINED", "UNQUARANTINING"}), "network_mode": "VPC", "subnet_ids": subnets, "security_group_ids": groups, "mmdsv2": _optional_bool(metadata.get("requireMMDSV2") if metadata is not None else None), "managed_s3": _optional_bool(mode.get("requireServiceS3Endpoint")), "additional_network_fields_present": additional_network, "additional_runtime_configuration_present": additional_runtime}


def main():
    parser = argparse.ArgumentParser(description="Read-only AWS inventory; never authorizes deployment.")
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--caller-arn", required=True, help="Exact current STS caller ARN, without wildcards")
    parser.add_argument("--region", required=True)
    parser.add_argument("--vpc-id", required=True)
    parser.add_argument("--subnet-id", required=True, action="append")
    parser.add_argument("--security-group-id", required=True, action="append")
    parser.add_argument("--runtime-id", required=True)
    args = parser.parse_args()
    target = CollectionTarget(args.account_id, args.caller_arn, args.region, args.vpc_id, tuple(args.subnet_id), tuple(args.security_group_id), args.runtime_id)
    try:
        target.validate()
        if os.environ.get("AWS_EC2_METADATA_DISABLED", "").lower() != "true":
            raise CollectionError("METADATA_LOOKUP_NOT_DISABLED")
        import boto3
        from botocore.config import Config
        config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 1})
        session = boto3.Session(region_name=target.region)
        clients = [session.client(name, config=config) for name in ("sts", "ec2", "bedrock-agentcore-control")]
        result = AwsEvidenceCollector(*clients).collect(target)
        print(json.dumps(result, sort_keys=True))
        return 0
    except CollectionError as error:
        print(json.dumps({"collection_status": "FAILED", "error": error.code, "deployment_authorized": False}, sort_keys=True))
        return 2
    except (BotoCoreError, ClientError, ImportError):
        print(json.dumps({"collection_status": "FAILED", "error": "CLIENT_SETUP_FAILED", "deployment_authorized": False}, sort_keys=True))
        return 2
    except Exception:
        print(json.dumps({"collection_status": "FAILED", "error": "UNEXPECTED_FAILURE", "deployment_authorized": False}, sort_keys=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
