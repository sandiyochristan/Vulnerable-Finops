"""Review-only link from a collector to a fixed non-authorizing receipt.

No lifecycle adapter is imported, accepted, called, or enabled here. This module
never transforms inventory into policy attestations and never authorizes AWS use.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib

from aws_evidence_collector import AwsEvidenceCollector, CollectionError, CollectionTarget, UNVERIFIED


TOP_LEVEL = frozenset({
    "schema_version", "collection_status", "deployment_authorized", "isolation_verified",
    "invocation_deny_verified", "caller_account_and_arn_match", "caller_arn_sha256",
    "started_at", "completed_at", "target", "vpc", "subnets", "security_groups",
    "route_tables", "subnet_route_tables", "vpc_endpoints", "runtime", "unverified_controls",
})
MAX_RECEIPT_AGE_SECONDS = 300


@dataclass(frozen=True)
class ReviewReceipt:
    result: str
    verdict: str = field(default="NOT_AUTHORIZED", init=False)
    scope: str = field(default="SELECTED_ACCOUNT_REGION_VPC_RUNTIME", init=False)
    aws_isolation_verified: bool = field(default=False, init=False)
    invocation_deny_verified: bool = field(default=False, init=False)
    deployment_authorized: bool = field(default=False, init=False)
    adapter_invoked: bool = field(default=False, init=False)
    attestations_created: bool = field(default=False, init=False)
    resource_details_exposed: bool = field(default=False, init=False)

    def __post_init__(self):
        if self.result not in {"INVALID_INPUT", "INVALID_TARGET", "COLLECTION_FAILED", "INVENTORY_INCOMPLETE", "INVENTORY_RECEIVED_UNVERIFIED"}:
            raise ValueError("Invalid fixed review result.")

    def as_dict(self):
        return {"result": self.result, "verdict": self.verdict, "scope": self.scope,
                "aws_isolation_verified": self.aws_isolation_verified,
                "invocation_deny_verified": self.invocation_deny_verified,
                "deployment_authorized": self.deployment_authorized,
                "adapter_invoked": self.adapter_invoked, "attestations_created": self.attestations_created,
                "resource_details_exposed": self.resource_details_exposed}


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


def _ids(items, field):
    if not isinstance(items, list) or not all(isinstance(item, dict) and isinstance(item.get(field), str) for item in items):
        return None
    ids = [item[field] for item in items]
    return set(ids) if len(ids) == len(set(ids)) else None


def inspect_inventory(target, inventory):
    """Check receipt shape/scope, never content provenance, safety or authority."""
    if type(target) is not CollectionTarget:
        return ReviewReceipt("INVALID_TARGET")
    try:
        target.validate()
    except CollectionError:
        return ReviewReceipt("INVALID_TARGET")
    if not isinstance(inventory, dict) or set(inventory) != TOP_LEVEL:
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if type(inventory.get("schema_version")) is not int or inventory["schema_version"] != 1 or inventory.get("collection_status") != "READS_RETURNED_NONATOMIC":
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if any(inventory.get(key) is not False for key in ("deployment_authorized", "isolation_verified", "invocation_deny_verified")) or inventory.get("caller_account_and_arn_match") is not True:
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    expected_target = {"account_id": target.account_id, "region": target.region, "vpc_id": target.vpc_id, "runtime_id": target.runtime_id}
    if inventory.get("target") != expected_target or inventory.get("caller_arn_sha256") != hashlib.sha256(target.caller_arn.encode()).hexdigest():
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    start, end = _timestamp(inventory.get("started_at")), _timestamp(inventory.get("completed_at"))
    now = datetime.now(timezone.utc)
    if start is None or end is None or start > end or end > now or (now - end).total_seconds() > MAX_RECEIPT_AGE_SECONDS:
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if not isinstance(inventory.get("vpc"), dict) or inventory["vpc"].get("vpc_id") != target.vpc_id:
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if _ids(inventory.get("subnets"), "subnet_id") != set(target.subnet_ids) or _ids(inventory.get("security_groups"), "group_id") != set(target.security_group_ids):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    route_tables = _ids(inventory.get("route_tables"), "route_table_id")
    route_map = inventory.get("subnet_route_tables")
    if route_tables is None or not route_tables or _ids(route_map, "subnet_id") != set(target.subnet_ids) or not all(isinstance(item.get("route_table_id"), str) and item["route_table_id"] in route_tables and isinstance(item.get("association"), str) and item["association"] in {"explicit", "main_implicit"} for item in route_map):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if any(not isinstance(item.get("routes"), list) for item in inventory["route_tables"]):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if not isinstance(inventory.get("vpc_endpoints"), list):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    runtime = inventory.get("runtime")
    expected_arn = f"arn:aws:bedrock-agentcore:{target.region}:{target.account_id}:runtime/{target.runtime_id}"
    if not isinstance(runtime, dict) or runtime.get("runtime_id") != target.runtime_id or runtime.get("arn") != expected_arn or runtime.get("network_mode") != "VPC" or runtime.get("subnet_ids") != sorted(target.subnet_ids) or runtime.get("security_group_ids") != sorted(target.security_group_ids):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    if type(runtime.get("mmdsv2")) is not bool or type(runtime.get("managed_s3")) is not bool:
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    unverified = inventory.get("unverified_controls")
    if not isinstance(unverified, list) or not all(isinstance(item, str) for item in unverified) or not set(UNVERIFIED).issubset(unverified):
        return ReviewReceipt("INVENTORY_INCOMPLETE")
    return ReviewReceipt("INVENTORY_RECEIVED_UNVERIFIED")


def collect_and_review(collector, target):
    """Run an explicit read-only collector, suppress details, and never invoke adapter."""
    if type(target) is not CollectionTarget or type(collector) is not AwsEvidenceCollector:
        return ReviewReceipt("INVALID_INPUT")
    try:
        target.validate()
    except CollectionError:
        return ReviewReceipt("INVALID_TARGET")
    try:
        inventory = collector.collect(target)
        return inspect_inventory(target, inventory)
    except Exception:
        # No raw exception, source values, or partial inventory is returned.
        return ReviewReceipt("COLLECTION_FAILED")
