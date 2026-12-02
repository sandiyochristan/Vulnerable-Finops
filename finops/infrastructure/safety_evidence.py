#!/usr/bin/env python3
"""Offline checklist consistency only; never grants AWS deployment authority."""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
import sys


MAX_AGE_SECONDS = 300
MAX_INPUT_BYTES = 1_000_000
KINDS = frozenset({"identity", "account", "deny", "network", "endpoints", "runtime"})
DENY_ACTIONS = frozenset({
    "bedrock-agentcore:InvokeAgentRuntime", "bedrock-agentcore:InvokeAgentRuntimeForUser",
    "bedrock-agentcore:InvokeAgentRuntimeCommand", "bedrock-agentcore:InvokeAgentRuntimeCommandShell",
})
POLICY_LAYERS = frozenset({"identity", "resource", "boundary", "session", "scp", "rcp", "endpoint"})
ENDPOINT_SERVICES = frozenset({"ecr.api", "ecr.dkr", "s3", "logs", "bedrock-agentcore", "bedrock-agentcore-control"})
RECORD_FIELDS = frozenset({"kind", "account_id", "region", "observed_at", "source_ref", "values"})


@dataclass(frozen=True)
class Assessment:
    checklist: str
    issues: tuple[str, ...]
    verdict: str = field(default="NOT_AUTHORIZED", init=False)
    aws_verified: bool = field(default=False, init=False)
    deployment_authorized: bool = field(default=False, init=False)

    def as_dict(self):
        return {"verdict": self.verdict, "checklist": self.checklist, "issues": list(self.issues),
                "aws_verified": self.aws_verified, "deployment_authorized": self.deployment_authorized}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key.")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Invalid numeric constant.")


def parse_evidence(raw):
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("Evidence exceeds size limit.")
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def _ids(value, prefix):
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and re.fullmatch(prefix + r"-(?:[0-9a-f]{8}|[0-9a-f]{17})", x) for x in value) and len(value) == len(set(value))


def _strings(value):
    return isinstance(value, list) and all(isinstance(x, str) and bool(x) for x in value) and len(value) == len(set(value))


def _caller_arn(value, account):
    if not isinstance(value, str):
        return False
    sts = f"arn:aws:sts::{account}:assumed-role/"
    if value.startswith(sts):
        return bool(re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}/[A-Za-z0-9+=,.@_-]{2,64}", value[len(sts):]))
    for kind in ("user", "role"):
        prefix = f"arn:aws:iam::{account}:{kind}/"
        if value.startswith(prefix):
            return bool(re.fullmatch(r"[A-Za-z0-9+=,.@_-]+(?:/[A-Za-z0-9+=,.@_-]+)*", value[len(prefix):]))
    return False


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def assess(bundle, *, now=None):
    """Assess normalized claims, never AWS state or authorization; no I/O."""
    now = datetime.now(timezone.utc) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware evaluation time is required.")
    now = now.astimezone(timezone.utc)
    issues = set()
    if not isinstance(bundle, dict) or set(bundle) != {"schema_version", "target", "records"} or type(bundle.get("schema_version")) is not int or bundle["schema_version"] != 1:
        return Assessment("INCOMPLETE", ("INVALID_BUNDLE",))
    target, records = bundle["target"], bundle["records"]
    required_target = {"account_id", "region", "runtime_id", "vpc_id", "subnet_ids", "security_group_ids"}
    if not isinstance(target, dict) or set(target) != required_target or not isinstance(records, list):
        return Assessment("INCOMPLETE", ("INVALID_TARGET_OR_RECORDS",))
    account, region, vpc, runtime_id = target["account_id"], target["region"], target["vpc_id"], target["runtime_id"]
    if not isinstance(account, str) or not re.fullmatch(r"[0-9]{12}", account) or not isinstance(region, str) or not re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]+", region) or not isinstance(runtime_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}-[A-Za-z0-9]{10}", runtime_id) or not isinstance(vpc, str) or not re.fullmatch(r"vpc-(?:[0-9a-f]{8}|[0-9a-f]{17})", vpc) or not _ids(target["subnet_ids"], "subnet") or not _ids(target["security_group_ids"], "sg"):
        return Assessment("INCOMPLETE", ("INVALID_TARGET",))
    by_kind = {}
    for item in records:
        if not isinstance(item, dict) or set(item) != RECORD_FIELDS or not isinstance(item.get("kind"), str) or item["kind"] not in KINDS:
            issues.add("INVALID_RECORD")
            continue
        kind = item["kind"]
        if kind in by_kind:
            issues.add("DUPLICATE_RECORD")
            continue
        by_kind[kind] = item
        if item["account_id"] != account or item["region"] != region:
            issues.add("SCOPE_MISMATCH")
        observed = _timestamp(item["observed_at"])
        if observed is None:
            issues.add("INVALID_TIMESTAMP")
        elif observed > now:
            issues.add("FUTURE_EVIDENCE")
        elif (now - observed).total_seconds() > MAX_AGE_SECONDS:
            issues.add("STALE_EVIDENCE")
        if not isinstance(item["source_ref"], str) or not 8 <= len(item["source_ref"].strip()) <= 512:
            issues.add("MISSING_SOURCE_REFERENCE")
        if not isinstance(item["values"], dict):
            issues.add("INVALID_RECORD_VALUES")
    if set(by_kind) != KINDS:
        issues.add("MISSING_RECORDS")

    def values(kind):
        item = by_kind.get(kind, {})
        return item.get("values") if isinstance(item.get("values"), dict) else {}

    identity = values("identity")
    caller = identity.get("caller_arn")
    if set(identity) != {"caller_arn"} or not _caller_arn(caller, account):
        issues.add("INVALID_CALLER_IDENTITY")
    governance = values("account")
    if set(governance) != {"dedicated_lab_attested"} or governance.get("dedicated_lab_attested") is not True:
        issues.add("LAB_ACCOUNT_NOT_ATTESTED")
    denial = values("deny")
    deny_fields = {"runtime_arn", "denied_actions", "layers_reviewed", "all_principal_contexts_reviewed", "exception_principals"}
    actions, layers = denial.get("denied_actions"), denial.get("layers_reviewed")
    expected_arn = f"arn:aws:bedrock-agentcore:{region}:{account}:runtime/{runtime_id}"
    if set(denial) != deny_fields or denial.get("runtime_arn") != expected_arn or not _strings(actions) or not DENY_ACTIONS.issubset(actions) or any("*" in x or "?" in x for x in actions) or not _strings(layers) or not POLICY_LAYERS.issubset(layers) or denial.get("all_principal_contexts_reviewed") is not True or denial.get("exception_principals") != []:
        issues.add("INVOCATION_DENY_INCOMPLETE")
    network = values("network")
    network_fields = {"vpc_id", "subnet_ids", "security_group_ids", "subnet_routes", "routes_complete", "ipv6_reviewed", "security_groups_reviewed"}
    if set(network) != network_fields or network.get("vpc_id") != vpc or not _ids(network.get("subnet_ids"), "subnet") or not _ids(network.get("security_group_ids"), "sg") or set(network.get("subnet_ids", [])) != set(target["subnet_ids"]) or set(network.get("security_group_ids", [])) != set(target["security_group_ids"]) or network.get("routes_complete") is not True or network.get("ipv6_reviewed") is not True or network.get("security_groups_reviewed") is not True:
        issues.add("NETWORK_EVIDENCE_INCOMPLETE")
    routes = network.get("subnet_routes")
    if not isinstance(routes, dict) or set(routes) != set(target["subnet_ids"]):
        issues.add("ROUTE_SCOPE_INCOMPLETE")
    elif any(not _strings(entries) or "local" not in entries or not set(entries).issubset({"local", "gateway_endpoint"}) for entries in routes.values()):
        issues.add("ROUTE_TARGET_UNSAFE_OR_AMBIGUOUS")
    endpoints = values("endpoints")
    endpoint_fields = {"vpc_id", "services", "interface_dns_reviewed", "policies_reviewed", "security_groups_reviewed"}
    services = endpoints.get("services")
    if set(endpoints) != endpoint_fields or endpoints.get("vpc_id") != vpc or not _strings(services) or not ENDPOINT_SERVICES.issubset(services) or endpoints.get("interface_dns_reviewed") is not True or endpoints.get("policies_reviewed") is not True or endpoints.get("security_groups_reviewed") is not True:
        issues.add("ENDPOINT_EVIDENCE_INCOMPLETE")
    runtime = values("runtime")
    if set(runtime) != {"runtime_id", "mmdsv2", "managed_s3"} or runtime.get("runtime_id") != runtime_id or runtime.get("mmdsv2") is not True or runtime.get("managed_s3") is not False:
        issues.add("RUNTIME_EVIDENCE_INCOMPLETE_OR_AMBIGUOUS")
    return Assessment("INCOMPLETE" if issues else "CONSISTENT_UNVERIFIED", tuple(sorted(issues)))


def main():
    parser = argparse.ArgumentParser(description="Offline evidence consistency check; never authorizes deployment.")
    parser.add_argument("evidence_path")
    args = parser.parse_args()
    try:
        with open(args.evidence_path, "rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        result = assess(parse_evidence(raw))
    except (OSError, ValueError, UnicodeError, RecursionError):
        result = Assessment("INCOMPLETE", ("INPUT_UNREADABLE_OR_INVALID",))
    print(json.dumps(result.as_dict(), sort_keys=True))
    return 2


if __name__ == "__main__":
    sys.exit(main())
