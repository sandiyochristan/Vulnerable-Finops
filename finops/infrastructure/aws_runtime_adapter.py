"""AWS AgentCore API adapter prototype, intentionally blocked before every call.

This is not an authorization boundary or a deployable IaC resource. No code in
this module verifies account, invocation-deny, endpoint, or network controls.
"""

import hashlib
import json
import re
import time

from botocore.exceptions import (
    BotoCoreError, ClientError, ConnectTimeoutError, ConnectionClosedError,
    EndpointConnectionError, ReadTimeoutError,
)

from runtime_lifecycle import LifecycleError, RuntimeSpec


class AdapterFailure(Exception):
    pass


class ControlsUnverified(AdapterFailure):
    pass


class ResourceMissing(AdapterFailure):
    pass


class AdapterRecoveryRequired(AdapterFailure):
    def __init__(self, runtime_id, operation_token, phase):
        super().__init__(f"Operation requires recovery during {phase}; verify denial independently.")
        self.runtime_id = runtime_id
        self.operation_token = operation_token
        self.phase = phase


RETRYABLE_CODES = {"ThrottlingException", "InternalServerException", "ServiceUnavailableException"}
RETRYABLE_TRANSPORT = (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError, ConnectionClosedError)
READ_ONLY = {"agentRuntimeArn", "agentRuntimeId", "agentRuntimeName", "agentRuntimeVersion", "createdAt", "lastUpdatedAt", "status", "workloadIdentityDetails", "ResponseMetadata"}
MANAGED = {"agentRuntimeArtifact", "roleArn", "networkConfiguration", "metadataConfiguration", "protocolConfiguration", "lifecycleConfiguration"}


class AwsRuntimeAdapter:
    """Boto3-compatible request prototype; all calls are unconditionally blocked."""

    def __init__(self, client, *, max_attempts=3, max_polls=8, interval_seconds=0.25, sleeper=time.sleep):
        if type(max_attempts) is not int or not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be 1 through 5")
        if type(max_polls) is not int or not 1 <= max_polls <= 50:
            raise ValueError("max_polls must be 1 through 50")
        if not isinstance(interval_seconds, (int, float)) or not 0 <= interval_seconds <= 5:
            raise ValueError("interval_seconds must be between 0 and 5")
        self._client = client
        self._max_attempts, self._max_polls = max_attempts, max_polls
        self._interval, self._sleep = interval_seconds, sleeper

    def _control_gate(self):
        # No caller-supplied Boolean, token, or callback can unblock this.
        # A reviewed verifier does not exist; retain this unconditional block.
        raise ControlsUnverified("Account, invocation denial, and private network controls are unverified.")

    def _call(self, method, **kwargs):
        for index in range(self._max_attempts):
            self._control_gate()
            try:
                return getattr(self._client, method)(**kwargs)
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code == "ResourceNotFoundException":
                    raise ResourceMissing("Runtime not found.") from None
                if code not in RETRYABLE_CODES:
                    raise AdapterFailure("AWS request failed; inspect through an authorized recovery process.") from None
            except RETRYABLE_TRANSPORT:
                pass
            except BotoCoreError:
                raise AdapterFailure("AWS client request failed; inspect through an authorized recovery process.") from None
            if index + 1 < self._max_attempts:
                self._sleep(self._interval)
        raise AdapterFailure("AWS request outcome may be uncertain after bounded retries.")

    def _token(self, operation_id, phase, spec, runtime_id=None):
        if not isinstance(operation_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", operation_id):
            raise AdapterFailure("A stable, nonsecret operation ID is required.")
        payload = json.dumps({"operation": operation_id, "phase": phase, "spec": spec.__dict__, "runtime_id": runtime_id}, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def _validate_spec(self, spec):
        if not isinstance(spec, RuntimeSpec):
            raise AdapterFailure("Invalid runtime specification.")
        try:
            spec.validate()
        except (LifecycleError, TypeError, ValueError, AttributeError):
            # Do not disclose untrusted spec values or exception text.
            raise AdapterFailure("Invalid runtime specification.") from None

    def _validate_id(self, runtime_id, spec):
        if not isinstance(runtime_id, str) or not re.fullmatch(re.escape(spec.name) + r"-[A-Za-z0-9]{10}", runtime_id):
            raise AdapterFailure("Runtime identifier does not match the specification.")

    def _wait_ready(self, runtime_id):
        for index in range(self._max_polls):
            result = self._call("get_agent_runtime", agentRuntimeId=runtime_id)
            status = result.get("status")
            if status == "READY":
                return result
            if status not in {"CREATING", "UPDATING"}:
                raise AdapterFailure("Runtime is failed or in an unexpected state.")
            if index + 1 < self._max_polls:
                self._sleep(self._interval)
        raise AdapterFailure("Runtime readiness was not confirmed within the polling limit.")

    def _inspect(self, actual, runtime_id, spec):
        if not isinstance(actual, dict):
            raise AdapterFailure("Runtime readback is malformed.")
        expected_arn = f"arn:aws:bedrock-agentcore:{spec.region}:{spec.account_id}:runtime/{runtime_id}"
        if actual.get("agentRuntimeId") != runtime_id or actual.get("agentRuntimeName") != spec.name or actual.get("agentRuntimeArn") != expected_arn:
            raise AdapterFailure("Runtime identity or account does not match.")
        for key, value in actual.items():
            if key not in READ_ONLY | MANAGED and value not in (None, [], {}, ""):
                raise AdapterFailure("Runtime has unmanaged or unexpected fields.")
        artifact = actual.get("agentRuntimeArtifact")
        if not isinstance(artifact, dict) or set(artifact) != {"containerConfiguration"} or not isinstance(artifact["containerConfiguration"], dict) or set(artifact["containerConfiguration"]) != {"containerUri"} or not isinstance(artifact["containerConfiguration"]["containerUri"], str):
            raise AdapterFailure("Runtime artifact is malformed or unmanaged.")
        role = actual.get("roleArn")
        if not isinstance(role, str) or not role.startswith(f"arn:aws:iam::{spec.account_id}:role/") or re.search(r"[?*]", role):
            raise AdapterFailure("Runtime execution role is malformed or outside the lab account.")
        net = actual.get("networkConfiguration")
        if not isinstance(net, dict) or set(net) != {"networkMode", "networkModeConfig"} or not isinstance(net.get("networkModeConfig"), dict):
            raise AdapterFailure("Runtime network is malformed or unmanaged.")
        mode = net["networkModeConfig"]
        if set(mode) - {"subnets", "securityGroups", "requireServiceS3Endpoint"}:
            raise AdapterFailure("Runtime network has unmanaged fields.")
        subnets, groups = mode.get("subnets"), mode.get("securityGroups")
        if not isinstance(subnets, list) or not isinstance(groups, list) or not all(isinstance(x, str) for x in subnets + groups):
            raise AdapterFailure("Runtime network is malformed.")
        if net["networkMode"] != "VPC" or len(subnets) != len(spec.subnets) or len(groups) != len(spec.security_groups) or set(subnets) != set(spec.subnets) or set(groups) != set(spec.security_groups):
            raise AdapterFailure("Runtime network differs from the specification.")
        s3 = mode.get("requireServiceS3Endpoint")
        if s3 is not True and s3 is not False:
            raise AdapterFailure("Managed S3 gateway status is ambiguous.")
        metadata = actual.get("metadataConfiguration")
        if metadata is not None and (not isinstance(metadata, dict) or set(metadata) - {"requireMMDSV2"} or ("requireMMDSV2" in metadata and type(metadata["requireMMDSV2"]) is not bool)):
            raise AdapterFailure("Runtime metadata is malformed or unmanaged.")
        protocol = actual.get("protocolConfiguration")
        if not isinstance(protocol, dict) or set(protocol) - {"serverProtocol", "port", "path"} or protocol.get("serverProtocol") != "HTTP" or protocol.get("port", 8080) != 8080 or protocol.get("path", "/invocations") != "/invocations":
            raise AdapterFailure("Runtime serving protocol differs from the specification.")
        lifecycle = actual.get("lifecycleConfiguration")
        if not isinstance(lifecycle, dict) or set(lifecycle) != {"idleRuntimeSessionTimeout", "maxLifetime"} or any(type(value) is not int or value <= 0 for value in lifecycle.values()):
            raise AdapterFailure("Runtime lifecycle settings are malformed or unmanaged.")
        mmds = isinstance(metadata, dict) and metadata.get("requireMMDSV2") is True
        return {"drift": s3 or not mmds or actual.get("roleArn") != spec.role_arn or artifact != spec.artifact(), "managed_s3": s3, "mmdsv2": mmds, "lifecycle": lifecycle, "protocol": protocol}

    def read(self, runtime_id, spec):
        self._control_gate()
        self._validate_spec(spec)
        self._validate_id(runtime_id, spec)
        return self._inspect(self._wait_ready(runtime_id), runtime_id, spec)

    def reconcile(self, runtime_id, spec, operation_id):
        self._control_gate()
        self._validate_spec(spec)
        self._validate_id(runtime_id, spec)
        token = self._token(operation_id, "update", spec, runtime_id)
        try:
            actual = self._wait_ready(runtime_id)
            before = self._inspect(actual, runtime_id, spec)
            if not before["drift"]:
                return runtime_id
            request = {"agentRuntimeId": runtime_id, "clientToken": token, "roleArn": spec.role_arn, "agentRuntimeArtifact": spec.artifact(), "metadataConfiguration": {"requireMMDSV2": True}, "lifecycleConfiguration": before["lifecycle"]}
            if before["protocol"] is not None:
                request["protocolConfiguration"] = before["protocol"]
            if before["managed_s3"]:
                request["networkConfiguration"] = spec.network()
                request["networkConfiguration"]["networkModeConfig"]["requireServiceS3Endpoint"] = False
            response = self._call("update_agent_runtime", **request)
            if response.get("agentRuntimeId") != runtime_id or response.get("agentRuntimeArn") != actual["agentRuntimeArn"] or response.get("status") not in {"UPDATING", "READY"}:
                raise AdapterFailure("Update response identity or status differs from expectations.")
            after = self._inspect(self._wait_ready(runtime_id), runtime_id, spec)
            if after["drift"] or after["lifecycle"] != before["lifecycle"] or after["protocol"] != before["protocol"]:
                raise AdapterFailure("Runtime readback differs from the intended settings.")
        except AdapterFailure:
            raise AdapterRecoveryRequired(runtime_id, token, "reconcile") from None
        return runtime_id

    def create(self, spec, operation_id):
        self._control_gate()
        self._validate_spec(spec)
        token = self._token(operation_id, "create", spec)
        runtime_id = None
        try:
            response = self._call("create_agent_runtime", clientToken=token, agentRuntimeName=spec.name, roleArn=spec.role_arn, agentRuntimeArtifact=spec.artifact(), networkConfiguration=spec.network(), protocolConfiguration={"serverProtocol": "HTTP"})
            candidate = response.get("agentRuntimeId")
            self._validate_id(candidate, spec)
            expected = f"arn:aws:bedrock-agentcore:{spec.region}:{spec.account_id}:runtime/{candidate}"
            if response.get("agentRuntimeArn") != expected or response.get("status") not in {"CREATING", "READY"}:
                raise AdapterFailure("Create response identity or state differs from expectations.")
            runtime_id = candidate
            return self.reconcile(runtime_id, spec, operation_id)
        except AdapterRecoveryRequired:
            raise
        except AdapterFailure:
            raise AdapterRecoveryRequired(runtime_id, token, "create") from None

    def delete(self, runtime_id, spec, operation_id):
        self._control_gate()
        self._validate_spec(spec)
        self._validate_id(runtime_id, spec)
        token = self._token(operation_id, "delete", spec, runtime_id)
        try:
            actual = self._wait_ready(runtime_id)
            self._inspect(actual, runtime_id, spec)
            response = self._call("delete_agent_runtime", agentRuntimeId=runtime_id, clientToken=token)
            if response.get("status") != "DELETING" or response.get("agentRuntimeId", runtime_id) != runtime_id:
                raise AdapterFailure("Delete response identity or status differs from expectations.")
            for index in range(self._max_polls):
                try:
                    state = self._call("get_agent_runtime", agentRuntimeId=runtime_id)
                except ResourceMissing:
                    return
                if state.get("status") not in {"DELETING", "READY"}:
                    raise AdapterFailure("Runtime deletion is failed or in an unexpected state.")
                if index + 1 < self._max_polls:
                    self._sleep(self._interval)
            raise AdapterFailure("Runtime deletion was not confirmed within the polling limit.")
        except AdapterFailure:
            raise AdapterRecoveryRequired(runtime_id, token, "delete") from None
