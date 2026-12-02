# Read-only AWS evidence collector

## Scope and status

`aws_evidence_collector.py` can perform an **operator-invoked, read-only inventory** of one specified commercial AWS account, region, VPC, set of subnets/security groups and an existing AgentCore runtime. It does not evaluate authorization. A successful response has `deployment_authorized: false`, `isolation_verified: false` and `invocation_deny_verified: false`. It is not connected to the AWS runtime adapter, Terraform VPC gate, deployment launcher or offline checklist. Those blocks remain in force.

This implementation has been exercised only with offline Botocore stubs and local mocks. **No AWS account was contacted**, no live permissions or responses were verified, and no deployment was performed. A successful stub test establishes request shapes and local handling, not actual AWS service behavior or isolation. The collector is not a production security scanner or a substitute for an independent review.

## What it reads

The collector validates the supplied identifiers and checks that STS, EC2 and AgentCore control-plane clients have the expected region, standard regional AWS endpoints and bounded SDK configuration. It verifies that the clients share the same SDK credential-provider object without reading credential values. It calls `sts:GetCallerIdentity` before and after collection and requires both the returned account and exact caller ARN to match the operator's target. It verifies VPC, subnet, security-group and route-table ownership and VPC IDs, plus the runtime ARN, ID, name, role account, VPC mode, selected subnets and security groups. Endpoints returned under the VPC filter are rejected if a supplied owner differs from the target; absent owner fields remain unknown.

These checks bind the returned observations to the requested identifiers under the configured client and AWS responses. They **do not** establish that the account is a dedicated lab, that identity or credentials stayed unchanged between checks, that custom DNS/proxies/trust roots are safe, or that AWS permissions prove isolation. The credential-provider identity check uses a private botocore attribute verified with the pinned SDK; it is not cryptographic proof and may fail on other versions. Account, region and caller checks cannot replace organizational controls.

Only these explicit API operations are dispatched by the collector:

- STS `GetCallerIdentity`.
- EC2 `DescribeVpcs`, `DescribeSubnets`, `DescribeSecurityGroups`, `DescribeRouteTables`, and `DescribeVpcEndpoints`.
- AgentCore control plane `GetAgentRuntime`.

The EC2 calls use VPC/ID filters and follow `NextToken` pages. A repeated/malformed token, duplicate resource, more than 20 pages per operation, missing selected resource, mismatched owner/VPC, unexpected runtime identity/network or unresolved route-table association fails the collection. Subnet route table mapping uses an explicit active association when present and otherwise the one active main route table, as documented by EC2. Missing or ambiguous associations fail; no absent route is inferred to be blocked. Route tables and VPC endpoints are collected for the **whole selected VPC**, while subnet and security-group IDs are selected explicitly. Calls are sequential and the result is **non-atomic**; infrastructure and credentials can change between reads and between the two STS checks.

The output contains allowlisted IDs, IPv4/IPv6 route destinations and target types, security-group protocol/port/CIDR/prefix/group references, endpoint topology, runtime network/metadata flags and a fixed list of unverified controls. It also emits SHA-256 hashes of the caller and runtime role ARNs rather than those ARNs. Hashes are deterministic and are not anonymization. Tags, names, descriptions, endpoint policy documents, raw AWS errors, STS user IDs and runtime environment variable values are not printed. Only the six explicitly recognized regional AWS endpoint service names are printed; other service names are redacted and flagged. Unknown target types, unknown endpoint services, missing metadata and unmodeled fields remain flagged or null rather than being called safe.

The AWS responses can themselves contain tags, policy documents and runtime environment variables. The SDK necessarily receives those responses transiently in process memory before the collector discards excluded values. Do not enable SDK debug logging, use crash dumps or otherwise capture raw responses. The allowlisted output still contains sensitive infrastructure metadata such as account IDs, runtime ARNs, CIDRs and topology. Handle stdout, terminals and any saved output using your organization's approved access controls, encryption and retention policies. Never place credentials, tokens or real customer data in arguments or repository files.

## Explicit operator invocation

This command makes real AWS **read requests** if run with valid approved credentials and an existing runtime. It is not run automatically by any deployment command. From the workspace root, install the isolated SDK dependency in `requirements-adapter.txt` if needed, then supply the exact target and caller ARN. The IDs below are examples only:

```sh
AWS_EC2_METADATA_DISABLED=true python finops/infrastructure/aws_evidence_collector.py \
  --account-id 123456789012 \
  --caller-arn arn:aws:sts::123456789012:assumed-role/lab/session \
  --region us-east-1 \
  --vpc-id vpc-12345678 \
  --subnet-id subnet-11111111 --subnet-id subnet-22222222 \
  --security-group-id sg-11111111 --security-group-id sg-22222222 \
  --runtime-id finops_lab-abcdefghij
```

Use the normal AWS credential chain, not secrets in command-line arguments. `AWS_EC2_METADATA_DISABLED=true` is required by the CLI to prevent instance metadata credential lookup. Other credential providers, such as role/SSO refresh, can make their own authentication requests or update local credential caches before the explicit reads; review them separately. The expected caller ARN is not a credential, but can identify a role/session and may appear in shell history. Unsupported caller forms, cross-account/shared VPC ownership, custom/FIPS endpoints and noncommercial partitions fail closed rather than falling back. The CLI returns code 0 only when its reads and local consistency checks return; code 0 is **not** a security or deployment approval. Errors return code 2 with a fixed nonsecret error code and no partial snapshot.

The caller must have permission for the applicable EC2 describe operations and `bedrock-agentcore:GetAgentRuntime`. AWS states STS `GetCallerIdentity` itself does not require an allow. Review the applicable AWS authorization reference, IAM, SCPs, permission boundaries, VPC endpoint policies and credential-provider behavior before granting any permission; do not attach broad permissions just to make collection succeed. EC2 describe operations can require account-wide resource scope, so independently restrict the principal and environment. Read operations may produce audit records, charges or rate-limiting. The CLI uses a pinned SDK, disables SDK-level retries, sets connection/read timeouts, and performs at most three application attempts per call; this is not a guaranteed total wall-clock deadline.

## What remains unknown

The collector does **not** retrieve or evaluate IAM policies, resource policies, session policies, permissions boundaries, SCPs, RCPs, VPC endpoint policies or all principal contexts. It cannot demonstrate an effective invocation deny. It does not test packet flow, all IPv6 paths, VPC peerings/transit gateways/VPNs, firewall policy, DNS behavior, other accounts, service-managed S3 rollout cohort, image provenance, runtime-role capabilities, employee identity or downstream authorization. It may report IPv6 rules or routes that AWS returned, but `ipv6_end_to_end_paths` remains unverified. A `false` or null runtime S3 flag is an observation, not a proof of global isolation. Raw route target omissions and unknown service names are signaled rather than interpreted.

IAM's [policy simulator limitations](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html) and [policy evaluation rules](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html) prevent treating a selected simulation as account-wide proof. [Reachability Analyzer](https://docs.aws.amazon.com/vpc/latest/reachability/how-reachability-analyzer-works.html) models selected IPv4 paths without sending packets and does not analyze IPv6. Independent review and separately approved live tests of specific contexts are still required, and neither tool alone proves all-principal deny or all-egress isolation. Do not turn a returned snapshot into `safety_evidence.py` attestations without verifying their provenance and scope; even that checklist never authorizes deployment.

## Offline tests

From the workspace root, after installing `requirements-adapter.txt`:

```sh
AWS_EC2_METADATA_DISABLED=true PYTHONDONTWRITEBYTECODE=1 \
  python -m unittest discover -s finops/infrastructure/tests \
  -p 'test_aws_evidence_collector.py' -v
```

Tests use dummy credentials, Botocore `Stubber` and local mocks, with no AWS requests. They cover validation before calls, exact account/caller/client binding, multiple pages, token cycles and limits, route table mapping, selected-resource mismatches, unknown metadata, sanitization, bounded errors and rejection of mutating operation names. The stubs do not prove actual AWS IAM effects, network properties or SDK credential-provider behavior in a live account.

References: [STS identity](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html), [EC2 route tables](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeRouteTables.html), [subnets](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeSubnets.html), [security groups](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeSecurityGroups.html), [VPC endpoints](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeVpcEndpoints.html), [AgentCore runtime readback](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_GetAgentRuntime.html), and [AgentCore VPC requirements](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html).
