"""Offline AgentCore runtime lifecycle prototype. No AWS client is accepted.

This models API-shaped calls only. It does not provision infrastructure, prove
IAM denial, inspect network routes, or make the blocked runtime deployable.
"""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re


class LifecycleError(Exception):
    """A fail-closed condition without raw API or credential details."""


class RecoveryRequired(LifecycleError):
    def __init__(self, runtime_id, operation_token, phase):
        super().__init__(f"Manual recovery required during {phase}; invocation remains denied.")
        self.runtime_id = runtime_id
        self.operation_token = operation_token
        self.phase = phase


class SimulatedTransient(Exception):
    pass


class SimulatedNotFound(Exception):
    pass


@dataclass(frozen=True)
class RuntimeSpec:
    name: str
    account_id: str
    region: str
    image_uri: str
    role_arn: str
    subnets: tuple[str, ...]
    security_groups: tuple[str, ...]

    def validate(self):
        valid_name = re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", self.name)
        valid_account = re.fullmatch(r"[0-9]{12}", self.account_id)
        valid_region = re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]+", self.region)
        prefix = f"{self.account_id}.dkr.ecr.{self.region}.amazonaws.com/"
        image = self.image_uri[len(prefix):] if self.image_uri.startswith(prefix) else ""
        valid_image = re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", image)
        role_prefix = f"arn:aws:iam::{self.account_id}:role/"
        valid_role = self.role_arn.startswith(role_prefix) and re.fullmatch(r"[A-Za-z0-9+=,.@_/-]+", self.role_arn[len(role_prefix):])
        valid_subnets = 1 <= len(self.subnets) <= 16 and len(set(self.subnets)) == len(self.subnets) and all(re.fullmatch(r"subnet-(?:[0-9a-f]{8}|[0-9a-f]{17})", x) for x in self.subnets)
        valid_groups = 1 <= len(self.security_groups) <= 16 and len(set(self.security_groups)) == len(self.security_groups) and all(re.fullmatch(r"sg-(?:[0-9a-f]{8}|[0-9a-f]{17})", x) for x in self.security_groups)
        if not all((valid_name, valid_account, valid_region, valid_image, valid_role, valid_subnets, valid_groups)):
            raise LifecycleError("Invalid simulated runtime specification.")

    def artifact(self):
        return {"containerConfiguration": {"containerUri": self.image_uri}}

    def network(self):
        return {"networkMode": "VPC", "networkModeConfig": {"subnets": list(self.subnets), "securityGroups": list(self.security_groups)}}


class SimulatedDenyGuard:
    """A test double, not an IAM evaluator or an authorization boundary."""

    def __init__(self, active=True):
        self.active = active
        self.checks = 0
        self.fail_at = None

    def require_denial(self):
        self.checks += 1
        if not self.active or self.checks == self.fail_at:
            raise LifecycleError("Simulated invocation denial is not active.")


class SimulatedAgentCore:
    """An in-memory API-shaped simulator; it contains no network or SDK code."""

    def __init__(self, initial_s3=False):
        self.initial_s3 = initial_s3
        self.records = {}
        self.requests = []
        self.create_tokens = {}
        self.update_tokens = {}
        self.delete_tokens = {}
        self.failures = {}
        self.after_failures = {}
        self.status_sequences = {}
        self.keep_on_delete = False
        self.ignore_metadata_update = False
        self.ignore_network_update = False

    def _call(self, operation, request):
        self.requests.append((operation, deepcopy(request)))
        remaining = self.failures.get(operation, 0)
        if remaining:
            self.failures[operation] = remaining - 1
            raise SimulatedTransient()

    def _fail_after(self, operation):
        remaining = self.after_failures.get(operation, 0)
        if remaining:
            self.after_failures[operation] = remaining - 1
            raise SimulatedTransient()

    def create_agent_runtime(self, **request):
        self._call("create", request)
        token = request["clientToken"]
        if token in self.create_tokens:
            return {"agentRuntimeId": self.create_tokens[token], "status": "CREATING"}
        runtime_id = request["agentRuntimeName"] + "-abcdefghij"
        if runtime_id in self.records:
            raise LifecycleError("Simulated runtime name already exists.")
        network = deepcopy(request["networkConfiguration"])
        if self.initial_s3 is not None:
            network["networkModeConfig"]["requireServiceS3Endpoint"] = self.initial_s3
        self.records[runtime_id] = {"agentRuntimeId": runtime_id, "agentRuntimeName": request["agentRuntimeName"], "roleArn": request["roleArn"], "agentRuntimeArtifact": deepcopy(request["agentRuntimeArtifact"]), "networkConfiguration": network, "metadataConfiguration": {}, "status": "READY"}
        self.create_tokens[token] = runtime_id
        self._fail_after("create")
        return {"agentRuntimeId": runtime_id, "status": "CREATING"}

    def get_agent_runtime(self, **request):
        self._call("get", request)
        runtime_id = request["agentRuntimeId"]
        if runtime_id not in self.records:
            raise SimulatedNotFound()
        result = deepcopy(self.records[runtime_id])
        sequence = self.status_sequences.get(runtime_id, [])
        if sequence:
            result["status"] = sequence.pop(0)
        return result

    def update_agent_runtime(self, **request):
        self._call("update", request)
        runtime_id = request["agentRuntimeId"]
        token = request["clientToken"]
        if token in self.update_tokens:
            return {"agentRuntimeId": self.update_tokens[token], "status": "UPDATING"}
        if runtime_id not in self.records:
            raise SimulatedNotFound()
        record = self.records[runtime_id]
        record["roleArn"] = request["roleArn"]
        record["agentRuntimeArtifact"] = deepcopy(request["agentRuntimeArtifact"])
        if not self.ignore_metadata_update:
            record["metadataConfiguration"] = deepcopy(request["metadataConfiguration"])
        if "networkConfiguration" in request and not self.ignore_network_update:
            record["networkConfiguration"] = deepcopy(request["networkConfiguration"])
        record["status"] = "READY"
        self.update_tokens[token] = runtime_id
        self._fail_after("update")
        return {"agentRuntimeId": runtime_id, "status": "UPDATING"}

    def delete_agent_runtime(self, **request):
        self._call("delete", request)
        runtime_id = request["agentRuntimeId"]
        token = request["clientToken"]
        if token in self.delete_tokens:
            return {"agentRuntimeId": self.delete_tokens[token], "status": "DELETING"}
        if runtime_id not in self.records:
            raise SimulatedNotFound()
        if self.keep_on_delete:
            self.records[runtime_id]["status"] = "DELETING"
        else:
            del self.records[runtime_id]
        self.delete_tokens[token] = runtime_id
        self._fail_after("delete")
        return {"agentRuntimeId": runtime_id, "status": "DELETING"}


class OfflineRuntimeLifecycle:
    """Single-owner simulation only; cannot take boto3 or a user-defined guard."""

    def __init__(self, client, guard, attempts=3):
        if type(client) is not SimulatedAgentCore or type(guard) is not SimulatedDenyGuard:
            raise TypeError("Only the built-in offline simulator and guard are supported.")
        if not isinstance(attempts, int) or not 1 <= attempts <= 10:
            raise ValueError("attempts must be between 1 and 10")
        self.client, self.guard, self.attempts = client, guard, attempts

    def _token(self, operation_id, phase, spec, runtime_id=None):
        if not isinstance(operation_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", operation_id):
            raise LifecycleError("A stable, nonsecret operation ID is required.")
        payload = json.dumps({"operation": operation_id, "phase": phase, "spec": spec.__dict__, "runtime_id": runtime_id}, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def _request(self, name, **request):
        for _ in range(self.attempts):
            self.guard.require_denial()
            try:
                return getattr(self.client, name)(**request)
            except SimulatedTransient:
                continue
        raise LifecycleError("Simulated API retries exhausted.")

    def _wait_ready(self, runtime_id):
        for _ in range(self.attempts):
            result = self._request("get_agent_runtime", agentRuntimeId=runtime_id)
            status = result.get("status")
            if status == "READY":
                return result
            if status not in {"CREATING", "UPDATING"}:
                raise LifecycleError("Runtime status is failed or unexpected.")
        raise LifecycleError("Simulated runtime readiness timed out.")

    def _network_status(self, actual, spec):
        network = actual.get("networkConfiguration")
        if not isinstance(network, dict) or not isinstance(network.get("networkModeConfig"), dict):
            raise LifecycleError("Runtime network is missing or malformed.")
        mode = network["networkModeConfig"]
        if set(network) - {"networkMode", "networkModeConfig"} or set(mode) - {"subnets", "securityGroups", "requireServiceS3Endpoint"}:
            raise LifecycleError("Runtime network contains unmodeled fields.")
        subnets, groups = mode.get("subnets"), mode.get("securityGroups")
        if not isinstance(subnets, list) or not isinstance(groups, list) or not all(isinstance(x, str) for x in subnets + groups):
            raise LifecycleError("Runtime network is missing or malformed.")
        if network.get("networkMode") != "VPC" or len(subnets) != len(spec.subnets) or len(groups) != len(spec.security_groups) or set(subnets) != set(spec.subnets) or set(groups) != set(spec.security_groups):
            raise LifecycleError("Runtime network differs from the managed specification.")
        s3 = mode.get("requireServiceS3Endpoint")
        if s3 is not True and s3 is not False:
            raise LifecycleError("Managed S3 gateway state is ambiguous.")
        return s3

    def _safe_identity(self, actual, runtime_id, spec):
        if actual.get("agentRuntimeId") != runtime_id or actual.get("agentRuntimeName") != spec.name:
            raise LifecycleError("Runtime identity does not match the managed specification.")
        allowed = {"agentRuntimeId", "agentRuntimeName", "roleArn", "agentRuntimeArtifact", "networkConfiguration", "metadataConfiguration", "status"}
        if set(actual) - allowed:
            raise LifecycleError("Runtime has unmodeled fields; automatic update is unsafe.")
        artifact = actual.get("agentRuntimeArtifact")
        if not isinstance(artifact, dict) or set(artifact) != {"containerConfiguration"}:
            raise LifecycleError("Runtime artifact is missing or unmodeled.")
        container = artifact["containerConfiguration"]
        if not isinstance(container, dict) or set(container) != {"containerUri"} or not isinstance(container["containerUri"], str):
            raise LifecycleError("Runtime artifact is missing or unmodeled.")
        metadata = actual.get("metadataConfiguration")
        if metadata is not None and (not isinstance(metadata, dict) or set(metadata) - {"requireMMDSV2"}):
            raise LifecycleError("Runtime metadata is malformed or unmodeled.")

    def read(self, runtime_id, spec):
        spec.validate()
        actual = self._wait_ready(runtime_id)
        self._safe_identity(actual, runtime_id, spec)
        s3 = self._network_status(actual, spec)
        metadata = actual.get("metadataConfiguration")
        if metadata is not None and not isinstance(metadata, dict):
            raise LifecycleError("Runtime metadata configuration is malformed.")
        mmdsv2 = isinstance(metadata, dict) and metadata.get("requireMMDSV2") is True
        return {"drift": s3 or not mmdsv2 or actual.get("roleArn") != spec.role_arn or actual.get("agentRuntimeArtifact") != spec.artifact(), "mmdsv2": mmdsv2, "managed_s3": s3}

    def reconcile(self, runtime_id, spec, operation_id):
        spec.validate()
        token = self._token(operation_id, "update", spec, runtime_id)
        try:
            actual = self._wait_ready(runtime_id)
            self._safe_identity(actual, runtime_id, spec)
            s3 = self._network_status(actual, spec)
            request = {"agentRuntimeId": runtime_id, "clientToken": token, "roleArn": spec.role_arn, "agentRuntimeArtifact": spec.artifact(), "metadataConfiguration": {"requireMMDSV2": True}}
            if s3:
                request["networkConfiguration"] = spec.network()
                request["networkConfiguration"]["networkModeConfig"]["requireServiceS3Endpoint"] = False
            self._request("update_agent_runtime", **request)
            if self.read(runtime_id, spec)["drift"]:
                raise LifecycleError("Readback differs from desired settings.")
        except (LifecycleError, SimulatedNotFound):
            raise RecoveryRequired(runtime_id, token, "reconcile") from None
        return runtime_id

    def create(self, spec, operation_id):
        spec.validate()
        token = self._token(operation_id, "create", spec)
        runtime_id = None
        try:
            self.guard.require_denial()
            response = self._request("create_agent_runtime", clientToken=token, agentRuntimeName=spec.name, roleArn=spec.role_arn, agentRuntimeArtifact=spec.artifact(), networkConfiguration=spec.network(), protocolConfiguration={"serverProtocol": "HTTP"})
            runtime_id = response["agentRuntimeId"]
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}-[A-Za-z0-9]{10}", runtime_id):
                raise LifecycleError("Invalid runtime identifier.")
            return self.reconcile(runtime_id, spec, operation_id)
        except RecoveryRequired:
            raise
        except (LifecycleError, SimulatedNotFound, KeyError):
            raise RecoveryRequired(runtime_id, token, "create") from None

    def delete(self, runtime_id, spec, operation_id):
        spec.validate()
        token = self._token(operation_id, "delete", spec, runtime_id)
        try:
            actual = self._wait_ready(runtime_id)
            self._safe_identity(actual, runtime_id, spec)
            self._network_status(actual, spec)
            self._request("delete_agent_runtime", agentRuntimeId=runtime_id, clientToken=token)
            for _ in range(self.attempts):
                try:
                    self._request("get_agent_runtime", agentRuntimeId=runtime_id)
                except SimulatedNotFound:
                    return
            raise LifecycleError("Simulated deletion did not complete.")
        except (LifecycleError, SimulatedNotFound):
            raise RecoveryRequired(runtime_id, token, "delete") from None
