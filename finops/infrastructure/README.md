# AgentCore Runtime Terraform lab

This is a **lab-only** AgentCore HTTP runtime configuration, execution role and runtime resource policy. Its default `VPC` mode is a non-deployable scaffold, blocked by a Terraform precondition until the controls described below can be enforced and verified. The separate `PUBLIC` lab mode requires explicit opt-in. Neither mode has been deployed or tested against AWS. It does not build an image or deploy a finance backend, DVAP, a model, an MCP endpoint, a VPC, or application authentication. The image must be the disabled-tool image built from `../agentcore`: `/ping` and `capabilities` are intended to work, while finance actions fail closed. Do not use real financial information or secrets. This is not production infrastructure.

For the operator launcher, read-only preflight, deployment gates and manual teardown process, see [DEPLOYMENT.md](DEPLOYMENT.md). The launcher does not currently deploy or destroy resources. The [API and provider support review](API-SUPPORT.md) explains why provider upgrades and one-time updates do not yet close the lifecycle gap. The [offline lifecycle prototype](RUNTIME-LIFECYCLE.md) is a simulation and cannot deploy a runtime. The separate [AWS adapter prototype](AWS-ADAPTER.md) remains hard-blocked before every client call. The [offline safety evidence checklist](SAFETY-EVIDENCE.md) checks claim consistency only and never authorizes deployment. The [read-only AWS collector](AWS-COLLECTOR.md) is a separate, operator-invoked inventory; it cannot verify isolation or authorize deployment. Its [lifecycle review link](LIFECYCLE-REVIEW.md) returns only a non-authorizing receipt and never calls the adapter.

## Security and limits

- `network_mode` defaults to `VPC`, which cannot be applied: its blocking precondition has no variable override. Set `network_mode = "PUBLIC"` and explicitly acknowledge public networking only for the disposable lab. `PUBLIC` is the runtime's network mode, not anonymous access: inbound authorization uses IAM SigV4. It does not implement deny-by-default egress, metadata-service controls, private networking or PrivateLink. Never substitute it where isolation is required.
- AWS states that runtimes without MMDSv2 enabled cannot be invoked after June 30, 2026. The pinned provider 6.47.0 does not expose the runtime metadata configuration. Its schema therefore cannot assert `requireMMDSV2` for either network mode. AWS documents an update API for enabling it, but an unmanaged post-create modification is not a substitute for declarative lifecycle management and has not been tested here. Treat both modes as unverified and potentially not invokable; do not deploy until the gap is resolved and tested.
- The resource policy permits `InvokeAgentRuntime` for the specified role and explicitly denies that action to all other principals on the runtime, even where their identity policy otherwise grants it. Use a dedicated same-account role with tightly controlled trust and permissions. The policy does not police management APIs, command APIs, user-ID delegation, future endpoints, or other permissions held by the role. Review these separately. No anonymous access or wildcard allow is created. Terraform emits a narrowly scoped identity-policy document but does not attach it to a caller.
- The runtime must be created before Terraform can attach its resource policy. During creation, policy replacement, and destruction there can be a window when other IAM-authorized identities in the account may invoke it. Before applying, restrict existing identity policies or apply an account-level guardrail that blocks other invokers throughout that window. Review changes and account policies; this configuration does not establish a global IAM boundary or protect against administrators changing it. The owner must verify the policy is attached before invocation.
- The role's trust uses the AWS-recommended source account and regional source ARN pattern. ECR pull access is restricted to the selected repository. The AWS-recommended logs, telemetry and metrics permissions include the service-specific scopes and wildcard resources required by some APIs. No Bedrock model, finance, DVAP, workload-token or secret permissions are granted. AWS's example is broader; additional capabilities require separate review, not blanket grants.
- Supply only a vetted ARM64 image from an existing private ECR repository in the **same account and region**, with a versioned tag. Use an immutable-tag repository and a new tag for every image; this configuration does not check image content, image architecture, tag immutability, registry policy or vulnerability status. It intentionally accepts a conservative subset of valid ECR names. Restrict who can push images. The default runtime endpoint follows the latest runtime version, so this is not a release-pinned production setup.
- The `aws` partition is expected: the ECR host constraint is for `amazonaws.com`. The selected region must support AgentCore Runtime. Default Terraform local state can contain sensitive operational information: protect it, avoid committing it, and use an access-controlled encrypted remote backend for a shared environment. AWS services, logging and image storage may incur charges.
- `terraform validate` and mock-provider tests check configuration and selected safeguards only. They cannot establish AWS IAM behavior, deployment readiness, successful container startup, or effective network isolation.

## Private VPC scaffold and prerequisites

The runtime schema accepts `network_mode = "VPC"`, `private_subnet_ids` and `private_security_group_ids`, but Terraform intentionally **fails the plan** even when IDs are valid. ID syntax and a successful mock test do not establish isolation. There is no switch to bypass the block. A future implementation must resolve the following before a security-reviewed change removes it:

1. Use a provider or a separately reviewed declarative deployment mechanism that can enforce and retain MMDSv2 throughout creation and updates. AWS states that code in a microVM can obtain the execution role's credentials from the metadata service even with MMDSv2; scope credentials and protect against untrusted code accordingly.
2. Determine from AWS whether the service-managed S3 gateway rollout is complete for the target account and region. AWS says new runtimes created after rollout no longer receive the service-managed gateway; older runtimes retain it until an update disables it. The API rejects `requireServiceS3Endpoint` on create and on new post-rollout runtimes. Pinned provider 6.47.0 exposes no such field, so Terraform cannot independently enforce or verify this behavior. Never assume a VPC setting alone blocks all egress.
3. Independently provision and audit the network in a **separate Terraform state and lifecycle** in the disposable account. Supply private subnets in the same VPC and supported AgentCore availability zones, and dedicated security groups. Verify route tables, IPv4 and IPv6 paths, peerings, transit gateways, firewalls, NACLs, DNS, security-group rules, VPC endpoint policies and all other egress paths. No NAT gateway or internet gateway path should be reachable for this isolated variant. The input IDs are neither audited nor managed by this stack.
4. In that network, provide private ECR API and ECR Docker interface endpoints, an S3 gateway endpoint associated with the correct route tables, and a CloudWatch Logs interface endpoint. Scope policies and security groups to the needed services; AWS documents restricting S3 access to the region's ECR layer bucket. Ensure private DNS and endpoint subnets work. For private inbound API access, separately provision and restrict the AgentCore data/control plane interface endpoints. VPC runtime mode alone does not make callers' API traffic private.
5. Confirm the AgentCore network service-linked role exists or the deployer can create it with AWS's documented `iam:CreateServiceLinkedRole` condition. Confirm supported region/AZ IDs and all endpoint prerequisites. Use a dedicated lab account, guard the policy attachment window, then conduct positive and negative network and invocation tests on an approved live deployment. Do not connect the synthetic finance backend, the local demo or DVAP.

Existing network dependencies are outside this stack's lifecycle. Destroy the runtime and wait for network-interface cleanup before changing or tearing down a lab-owned VPC; retain the existing invocation guardrail until deletion finishes. The runtime role and resource policy remain governed by this stack, while pre-existing subnets, security groups and endpoints must be managed separately. No private backend integration is implemented or verified.

References: [VPC configuration](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html), [VPC API and S3 rollout](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_VpcConfig.html), [runtime security and MMDSv2](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-security-best-practices.html).

## Prerequisites

Terraform 1.7 or newer for the mock tests (1.5 or newer for the configuration), AWS provider 6.47.0, Docker capable of building ARM64 images, AWS CLI and credentials for a disposable account. Confirm the region supports AgentCore Runtime. The deployment identity needs permissions to create, read, update and delete the listed AgentCore and IAM resources, and narrowly scoped `iam:PassRole` for the execution role. Confirm permission boundaries, SCPs and the runtime resource policy API permit the requested actions. Set up and restrict a same-account invoker role separately.

Build and publish the vetted container to an **existing** private ECR repository using your approved workflow. For example, from `finops/agentcore`, `docker build --platform linux/arm64 -t finops-agentcore:lab-v1 .`; authenticate to ECR, tag and push it with the ECR repository's full URI. Verify the pushed image and ARM64 architecture before deployment. The local container build has previously failed in this environment; no successfully built image is supplied.

## Validate, plan, apply

From `finops/infrastructure`, create a private, uncommitted `terraform.tfvars` file for your disposable lab account. This example selects public networking and is not network-isolated. The account ID, region and image address below are illustrative only:

```hcl
aws_region                 = "us-east-1"
lab_account_id             = "123456789012"
image_uri                  = "123456789012.dkr.ecr.us-east-1.amazonaws.com/finops-lab:lab-v1"
invoker_role_arn           = "arn:aws:iam::123456789012:role/finops-lab-invoker"
execution_role_name        = "finops-lab-execution"
network_mode               = "PUBLIC" # lab only, not network-isolated
acknowledge_public_network = true
```

Choose an unused role and runtime name. The provider rejects a different AWS account. The caller role must already exist. No credentials should be placed in the variables file.

```sh
terraform init
terraform fmt -check -recursive
terraform validate
terraform test                         # mock provider; no AWS deployment
terraform plan -out=lab.tfplan
# Do not apply until MMDSv2 and the other limitations above are resolved.
# If approved after resolution, review the target account and IAM guardrail,
# then explicitly run: terraform apply lab.tfplan
# Once applied: terraform output runtime_arn
# Once applied: terraform output invoker_identity_policy
```

`terraform test` uses fake IDs and makes no AWS calls. Apply is intentionally a separate, deliberate operator step. After apply, inspect the runtime resource policy and identity policies. Have an administrator attach the generated identity policy to the chosen invoker role if needed, with appropriate session and trust restrictions. Verify both that the designated role can invoke and that a different role is denied, and test that the finance action fails closed. Use only synthetic inputs. Inspect AWS runtime status and logs if startup fails. No such live verification has been performed here.

To invoke after validation, assume the designated role and use the AWS SDK's `bedrock-agentcore` `InvokeAgentRuntime` API with the runtime ARN, `contentType="application/json"`, a session ID and payload `{"action":"capabilities"}`. See `../agentcore/README.md` and the AWS invocation guide below. The selected role's permissions and the effective policies on both the runtime and DEFAULT endpoint must permit the request. The DEFAULT endpoint is service-created; this configuration does not attach a separate endpoint resource policy.

## Teardown

Run `terraform plan -destroy` and review all resources, then `terraform destroy`. As noted above, maintain the account-level invocation guardrail until deletion is complete. Confirm runtime, resource policy and role removal in AWS. The image, repository, service-created logs, any separately attached caller policy and any other pre-existing resources are not managed by this configuration and may remain billable. Inventory them and remove only lab-owned items, following retention requirements. Remove local state, plans and variable files securely when no longer needed; never delete shared resources.

References: [AgentCore runtime permissions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html), [inbound authorization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-oauth.html), [resource-based policies](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/resource-based-policies.html), [network and IAM security](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-security-best-practices.html), [runtime invocation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html), [Terraform runtime resource](https://registry.terraform.io/providers/hashicorp/aws/6.47.0/docs/resources/bedrockagentcore_agent_runtime), [Terraform resource policy](https://registry.terraform.io/providers/hashicorp/aws/6.47.0/docs/resources/bedrockagentcore_resource_policy).
