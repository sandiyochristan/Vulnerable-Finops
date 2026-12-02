# Non-authorizing lifecycle inventory review

## Scope and limits

`lifecycle_review.py` links an explicitly invoked read-only `AwsEvidenceCollector` to a **minimal review receipt**. It is not a deployment or security approval workflow. The module never imports, accepts or invokes the AgentCore lifecycle adapter, never creates checklist attestations, and never interprets an inventory as effective IAM denial or network isolation. The adapter's independent unconditional gate, the Terraform VPC precondition and the blocked deployment launcher are unchanged.

Every receipt has `verdict: NOT_AUTHORIZED`, `deployment_authorized: false`, `aws_isolation_verified: false`, `invocation_deny_verified: false`, `adapter_invoked: false`, `attestations_created: false`, and `resource_details_exposed: false`. The fixed `scope` says only `SELECTED_ACCOUNT_REGION_VPC_RUNTIME`, describing the requested selection rather than a verified AWS location; the output does not include account IDs, caller ARNs, runtime IDs, VPC IDs, policy documents, network topology or raw errors. The caller must retain target context separately. The receipt is not a signed or tamper-proof artifact, and Python code cannot replace independently administered AWS controls.

This work used only local fakes and Botocore stubs. No AWS account was contacted, no policy or network behavior was verified, and no deployment was performed. If an operator later calls `collect_and_review` with a real collector and approved credentials, **the collector will make real read requests** as described in [AWS-COLLECTOR.md](AWS-COLLECTOR.md). It may transiently receive sensitive runtime environment values or policy documents in process memory, even though neither the collector's output nor the review receipt prints them. Use an appropriately controlled environment, never enable SDK debug logs, and protect stdout, state and credentials.

## How the link behaves

1. `collect_and_review(collector, target)` accepts the exact collector and target types and checks target syntax before invoking the collector. It does not construct SDK clients or resolve credentials. The collector itself verifies the scoped caller/account and client configuration, follows its read-only operation allowlist and produces a non-atomic snapshot or fails.
2. `inspect_inventory(target, inventory)` checks only the outer inventory schema, self-reported non-authorizing flags, target identifiers, caller-ARN hash consistency, selected subnet/security-group membership, route-table mapping references, runtime ID/network fields, explicit Boolean MMDS/S3 fields and presence of the collector's unverified-control labels. It rejects missing, malformed, mismatched or contradictory outer fields. It also rejects invalid, future, out-of-order or more-than-five-minute-old declared completion timestamps. These are **untrusted values**: matching labels, hashes and local timestamps do not authenticate their source or prove freshness or AWS state.
3. A structurally consistent input yields `result: INVENTORY_RECEIVED_UNVERIFIED`. This name confirms receipt and limited shape/scope checks only. It is not a completeness guarantee or a positive security result. In particular, the link does not interpret security-group rules, route destinations, endpoint policies, identity policies, MMDS values or S3 values as safe: an explicit `mmdsv2: false` or `managed_s3: true` may still yield this receipt, and deployment remains blocked. Missing/null MMDS or S3 values yield `INVENTORY_INCOMPLETE`, including legitimate post-rollout cases where AWS may omit an S3 field.
4. Invalid inputs or targets yield `INVALID_INPUT` or `INVALID_TARGET` before collection. Missing or inconsistent inventory yields `INVENTORY_INCOMPLETE`. Collector errors and unexpected exceptions yield `COLLECTION_FAILED`; the link deliberately suppresses the original exception and all partial inventory. Consult the collector's separate sanitized error output under approved controls if diagnosis is needed. No result contains collected values or grants permission.

The five-minute timestamp threshold is only a conservative local format/age check; it is not attested, does not ensure a consistent point-in-time snapshot, and cannot verify that state did not change while collecting or after the receipt. This reviewer cannot prove a dedicated account, live IAM/SCP/RCP/endpoint-policy effects, all-principal invocation denial, network paths, IPv6 behavior, metadata security, image provenance, or downstream identity/authorization. It does not convert the inventory into `safety_evidence.py` assertions. Even the independent offline checklist is always non-authorizing.

## Use

This is a Python library with no standalone deployment command. Given an already constructed, operator-approved `AwsEvidenceCollector` and `CollectionTarget`, a caller can explicitly request the read-only collection and obtain only the receipt:

```python
from lifecycle_review import collect_and_review

receipt = collect_and_review(collector, target)
print(receipt.as_dict())
```

The collector and target variables must be constructed as described in [AWS-COLLECTOR.md](AWS-COLLECTOR.md); the code above is illustrative and does not create clients. A real call has the read-side and credential-provider implications in that guide. Do not bind receipt fields to the adapter's control gate, use them as an automatic deployment condition, or change the Terraform gate. Keep any raw inventory and credential material under separate approved controls.

## Offline validation

After installing `requirements-adapter.txt`, run from the workspace root:

```sh
AWS_EC2_METADATA_DISABLED=true PYTHONDONTWRITEBYTECODE=1 \
  python -m unittest discover -s finops/infrastructure/tests \
  -p 'test_lifecycle_review.py' -v
```

The tests use fictional inputs, fake collectors and the real collector with Botocore stubs. They exercise successful and incomplete receipts, caller mismatch, stale/future timestamps, errors containing sensitive strings, malformed route references, and a separate attempt to call the unmodified adapter. They also check that neither a supplied inventory nor a receipt creates checklist attestations or reaches a mutating AWS method. These tests do not establish real AWS behavior, live identity, IAM denial, network isolation, or deployability.
