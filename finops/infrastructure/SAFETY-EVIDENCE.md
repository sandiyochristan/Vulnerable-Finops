# Offline AWS safety evidence checklist

## Non-authorizing by design

`safety_evidence.py` checks the **shape, scope and internal consistency of caller-supplied claims**. It does not connect to AWS, read the references in the claims, authenticate their authors, verify timestamp authenticity, interpret IAM policies, inspect VPC resources or run live tests. It is not connected to the blocked AWS adapter, Terraform VPC gate or deployment launcher. **Every result is `NOT_AUTHORIZED` with `aws_verified: false` and `deployment_authorized: false`**, including `CONSISTENT_UNVERIFIED`. Never use this output to permit AWS calls, remove a deployment block or conclude that an account or network is safe.

A source reference is just a caller-provided string. The evaluator cannot tell whether a record was fabricated, altered, incomplete, collected from the claimed account, or stale despite a recent timestamp. The five-minute age threshold is a conservative checklist heuristic for the declared timestamps, not a guarantee that AWS state has not changed. Evidence may drift immediately after collection. All fields and route classifications require independent validation against authoritative AWS sources by a qualified reviewer; actual network and policy behavior requires separately approved, scoped live verification.

The required runtime record describes a runtime ID and MMDS/S3 state **after** a runtime exists. The checklist therefore cannot establish pre-creation guardrails and must never be used to authorize a creation. Its strict S3 rule requires an explicitly reported Boolean `false`; AWS's post-rollout behavior may return a missing field and be marked incomplete even for a legitimate private configuration. Do not reinterpret an omitted field as proof of isolation.

## Running the offline check

From the workspace root, with Python 3.10 or newer, point to a local JSON file containing normalized, nonsecret evidence records:

```sh
python finops/infrastructure/safety_evidence.py /path/to/review-evidence.json
```

The command reads that file only and prints JSON with `verdict`, `checklist`, `issues`, `aws_verified`, and `deployment_authorized`. It always exits with code **2** because it does not authorize deployment; `--help` exits 0. It does not print source references, account identifiers, raw input or file errors. Avoid placing credentials, bearer tokens, policy secrets, customer data or other sensitive material in the input. Store any evidence files under your organization's approved access, encryption and retention controls, not in this repository.

`checklist` is `INCOMPLETE` when any tested issue is found; otherwise it is `CONSISTENT_UNVERIFIED`. The latter means only that the supplied values passed these limited checks. It is not an AWS finding, a security approval, a positive readiness verdict, or evidence of any live state. The parser rejects duplicate JSON object keys, non-finite numeric constants and files over 1,000,000 bytes. Unknown fields are rejected rather than silently ignored. No values or issue codes can make the verdict authorize deployment.

## Normalized input contract

The root JSON object has exactly `schema_version` (integer `1`), `target`, and `records`. `target` has exactly:

- `account_id`: 12-digit commercial AWS account ID; `region`: commercial-region-shaped string.
- `runtime_id`: AgentCore runtime ID, including its generated suffix.
- `vpc_id`: VPC ID; `subnet_ids` and `security_group_ids`: nonempty lists of unique AWS-shaped IDs.

`records` contains exactly one object for each kind below. Every record has exactly `kind`, `account_id`, `region`, `observed_at`, `source_ref`, and `values`. Account and region must match the target. `observed_at` is an ISO 8601 timestamp with an explicit UTC offset; future times, invalid times and times more than five minutes before the evaluator's system clock are marked incomplete. `source_ref` must be a nonempty reference of 8–512 characters; it is not resolved or authenticated. Use references to the controlled evidence repository, not credentials.

| Record kind | Required `values` fields | Limited consistency check |
| --- | --- | --- |
| `identity` | `caller_arn` | ARN has the target account and supported IAM/STS principal form. This does not establish account purpose or permissions. |
| `account` | `dedicated_lab_attested` | Must be Boolean `true`; this is an unauthenticated claim, not an account classification. |
| `deny` | `runtime_arn`, `denied_actions`, `layers_reviewed`, `all_principal_contexts_reviewed`, `exception_principals` | Runtime ARN must match the target. Actions must name the runtime invoke, invoke-for-user, command and command-shell actions without wildcards. Reviewed layers must include `identity`, `resource`, `boundary`, `session`, `scp`, `rcp`, and `endpoint`; the list records review of applicability, not a claim every layer applies. The context flag must be `true` and exceptions must be an empty list. None of this verifies effective denial. |
| `network` | `vpc_id`, `subnet_ids`, `security_group_ids`, `subnet_routes`, `routes_complete`, `ipv6_reviewed`, `security_groups_reviewed` | IDs must match the target. `subnet_routes` maps every target subnet ID to unique route-target class strings including `local` and optionally `gateway_endpoint`; other or unknown classes are marked incomplete. The review flags must be `true`. This coarse representation omits destination CIDRs, endpoint behavior, rule details, peerings and many other controls. |
| `endpoints` | `vpc_id`, `services`, `interface_dns_reviewed`, `policies_reviewed`, `security_groups_reviewed` | VPC must match; service names must include `ecr.api`, `ecr.dkr`, `s3`, `logs`, `bedrock-agentcore`, and `bedrock-agentcore-control`; review flags must be `true`. These names and flags do not prove endpoints exist or restrict traffic. |
| `runtime` | `runtime_id`, `mmdsv2`, `managed_s3` | Runtime ID must match; MMDSv2 must be Boolean `true` and managed S3 gateway Boolean `false`. No runtime property is fetched or verified. |

Nonempty arrays must contain unique nonempty strings; flags must be actual JSON Booleans, not `0`, `1` or strings. A record with an additional field, a duplicate kind, a different account/region/runtime or malformed IDs makes the checklist incomplete. The target and record labels themselves are untrusted. The commercial partition is intentionally the only supported form; this schema is not a generalized AWS policy or networking model.

## Why the checklist is not proof

- [AWS IAM policy evaluation](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html) depends on principal and request context and applicable identity, resource, session, boundary, organization and endpoint policies. A single policy document or a self-reported list cannot establish effective deny for every principal, resource, endpoint and context. Runtime and endpoint resource policies require separate consideration. An STS caller-account match does not prove the account is a disposable lab.
- The [IAM policy simulator](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html) does not make a live service request, does not support RCPs, and can differ from live evaluation for endpoint policies, role chaining, and missing context. Simulated outcomes cover only selected identities, actions, resources and inputs; they do not prove account-wide denial.
- [Reachability Analyzer](https://docs.aws.amazon.com/vpc/latest/reachability/how-reachability-analyzer-works.html) models specified source/destination paths and does not send packets or analyze the data plane; it analyzes IPv4 rather than IPv6. It cannot by itself prove that all possible egress is blocked. A local route or gateway endpoint may still reach other resources or services, and restrictive-looking CIDRs or security groups can be undermined by routes, peerings, gateways, endpoints, DNS or changed policies. The coarse `subnet_routes` field cannot represent those details.
- [AgentCore VPC documentation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html) identifies private endpoint and network requirements. The evaluator does not validate endpoint IDs, endpoint policies, private DNS, ECR image access, the service-managed S3 rollout, runtime metadata, or service-linked-role behavior. MMDSv2 does not prevent code in the microVM from obtaining its execution-role credentials.

## Offline tests

Install `requirements-adapter.txt` for the existing adapter-gate test, then from the workspace root:

```sh
AWS_EC2_METADATA_DISABLED=true PYTHONDONTWRITEBYTECODE=1 \
  python -m unittest discover -s finops/infrastructure/tests \
  -p 'test_safety_evidence.py' -v
```

The fixtures are fictional. Tests cover missing, malformed, duplicate, inconsistent, stale and future-dated records; identity, denial, route, endpoint and metadata ambiguity; input parsing; and non-disclosure of supplied identifiers. They also check that even a syntactically consistent fixture cannot open the adapter's unmodified hard gate. They do not exercise AWS or assert real-world security.
