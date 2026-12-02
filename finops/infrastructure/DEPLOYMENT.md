# AgentCore deployment launcher and operator guide

## Status: deployment is blocked

There is **no operational one-click deployment**. `deployment_launcher.py` is a read-only preflight and refuses both deployment and automatic teardown before running Docker, ECR, Terraform apply, or any destructive command. This is deliberate: the current private VPC Terraform mode has a non-overridable deployment block, and AWS's MMDSv2 requirement and private-network isolation are not established by the pinned provider. The local finance backend and identity prototype are not a deployable production integration. Do not remove these blocks or switch to `PUBLIC` to work around them. See `API-SUPPORT.md` for the current AWS API, Terraform provider and CloudFormation investigation and the limitations of a custom lifecycle provider.

The launcher never writes an image, invokes an agent, runs Terraform, or deletes resources. Its `--verify-aws` option on `dry-run` alone explicitly requests read-only STS `GetCallerIdentity`; the AWS credential chain may also need network access to refresh credentials. Without that option, the launcher does not make AWS calls. A successful account match confirms only which account supplied the credentials, not that the account is disposable, the caller has least privilege, a region supports AgentCore, or networking is isolated. Failed STS calls do not display raw AWS error text.

All actions currently return exit code **2**, including a syntactically valid dry run, because the overall deployment remains blocked. Treat this as a readiness failure, not a completed deploy. Invalid input also returns 2. `--help` returns 0. The script performs no health check or invocation, and never infers success from mock tests.

## Run the preflight

From the workspace root, with Python 3.10 or newer:

```sh
python finops/infrastructure/deployment_launcher.py dry-run \
  --environment lab-dev \
  --account-id 123456789012 \
  --region us-east-1
```

These values are examples, not a real account. The launcher reports whether the Terraform, Docker and AWS CLI commands are on `PATH`; this does not check their versions, whether the Docker daemon works, or AWS access. The name `lab-dev` is an operator-selected label, not proof of an isolated environment. An image URI is optional during preflight:

```sh
python finops/infrastructure/deployment_launcher.py dry-run \
  --environment lab-dev --account-id 123456789012 --region us-east-1 \
  --image-uri 123456789012.dkr.ecr.us-east-1.amazonaws.com/finops-lab:lab-v1
```

The launcher checks URI format, account, region and rejects a `latest` tag. It does not inspect or authenticate an image, verify immutable tags, or contact ECR. If you have approved read-only credentials and want to check their account, add `--verify-aws`; STS uses the normal AWS credential chain, with EC2 metadata lookup disabled. Keep credentials out of arguments, output and files in this repository. A mismatch, missing AWS CLI or failed STS request is reported, and no further action is taken. This call uses a public AWS API route unless your AWS environment independently routes it through PrivateLink.

Both commands below are intentionally blocked. A matching teardown confirmation merely verifies operator intent and still cannot delete anything:

```sh
python finops/infrastructure/deployment_launcher.py deploy \
  --environment lab-dev --account-id 123456789012 --region us-east-1 \
  --image-uri 123456789012.dkr.ecr.us-east-1.amazonaws.com/finops-lab:lab-v1

python finops/infrastructure/deployment_launcher.py teardown \
  --environment lab-dev --account-id 123456789012 --region us-east-1 \
  --confirm DELETE:lab-dev:123456789012
```

For local validation, run `python -m unittest discover -s finops/infrastructure/tests -p 'test_deployment_launcher.py' -v`. The tests substitute fake executables and do not deploy to AWS. Separately, Terraform 1.7 or newer can run the mock-provider suite as documented in `README.md`. Mock tests do not prove cloud connectivity, policy enforcement, or isolation.

## What must be completed before a deploy implementation

These are engineering and review gates, not commands the current launcher can perform:

1. **Account and cost controls.** Establish a disposable AWS account and region, a dedicated deployment role and tightly controlled invoker role; independently verify their account, trust policies, SCPs, permission boundaries and budget alerts. Prevent unauthorized invocation during the interval between runtime creation and resource-policy attachment. Confirm regional AgentCore availability, supported availability-zone IDs and quotas. A target string or STS match alone is insufficient.
2. **Private network.** Provision the network separately, without a route to an internet or NAT gateway, and independently audit IPv4/IPv6 routing, DNS, security groups, endpoint policies, peerings and all other egress paths. Provide the required private ECR API/Docker and Logs interface endpoints, S3 gateway endpoint and restricted AgentCore API endpoints; verify routing, private DNS and ECR layer access. Resolve the service-managed S3 gateway's rollout-dependent behavior. VPC mode alone is not proof of complete isolation. See `README.md` for specific prerequisites and the non-overridable Terraform gate.
3. **MMDSv2 and runtime lifecycle.** AWS requires `metadataConfiguration.requireMMDSV2 = true` for runtime invocation. Provider 6.47.0 cannot declare this runtime setting and does not control the legacy service-managed S3 option. Choose and test a reviewed deployment mechanism that manages the required controls throughout creation, update and deletion. Verify actual deployed settings with the AWS API. An undocumented out-of-band mutation is not a verified or repeatable solution.
4. **Identity and backend boundary.** Independently finish and review end-user authentication, trusted employee mapping, downstream request authentication, authorization, replay controls, key management and transport. The [identity contract](../agentcore/IDENTITY-CONTRACT.md) describes a local prototype and an unfinished downstream design; the [backend](../backend/README.md) default synthetic `X-User` is impersonable. Do not expose or connect that demo backend, its local bridge or DVAP. The current AWS container's finance functionality must remain disabled.
5. **Artifact.** Only after the controls are implemented and reviewed, build the vetted container for the required architecture, scan it, push to an existing same-account, same-region private ECR repository with an immutable versioned tag, and verify the remote image digest and architecture. The launcher currently performs none of those steps; a local build attempt has failed in this environment.
6. **Deploy and verify.** Only after all gates pass, implement a reviewed launcher path that locks and checks the intended Terraform state, generates and reviews a plan, applies it, waits for the runtime to become ready, and validates metadata, network, identity policies and both authorized and unauthorized invocation paths. Verify `capabilities` with a properly authenticated role and confirm finance actions remain disabled. Test network denial and image provenance in the actual isolated account. Neither this repository nor the launcher has performed these cloud checks.

## Costs and limits

A future deployment can incur AgentCore Runtime CPU and memory charges, ECR image storage, CloudWatch Logs, VPC interface endpoints, S3 and network transfer charges. Endpoint hourly and data-processing costs may continue while the lab is idle. If separate model, gateway or other services are added, they have their own charges. Rates depend on region, runtime version and use; estimate with current [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) and the relevant [AWS PrivateLink pricing](https://aws.amazon.com/privatelink/pricing/), ECR, CloudWatch and S3 pages. No actual usage or cost estimate is available for this undeployed configuration. Set budgets and stop or remove only lab-owned resources after review.

## Manual teardown for an already-existing lab

The launcher does not automate deletion. If an authorized operator previously created resources independently, preserve the account-level invocation guardrail throughout teardown and use a separately approved change process:

1. Identify the exact dedicated account, region, environment, Terraform backend/workspace and state. Verify the account independently with STS and check that the state belongs to that environment. Do not assume the environment label verifies account identity.
2. Inventory the state and review a `terraform plan -destroy` using the correct state, credentials, region and variable file. Check every proposed deletion. Stop if the plan includes shared or unexpected resources. Never use a different workspace or account to make a plan succeed.
3. Have an authorized operator explicitly confirm the target and approve the reviewed destroy plan. Apply only that exact saved plan through the normal Terraform approval process. Confirm runtime, policy and role deletion, and wait for network-interface cleanup before modifying the separately managed VPC.
4. Inventory retained ECR images, repositories, service logs, caller-role policies, endpoint resources, plans, and state. They are outside this stack or can persist after runtime deletion. Remove only lab-owned resources under retention requirements. Keep protected state and audit records until their retention period ends.

If the state cannot be identified or a plan cannot be reviewed, stop and use your organization's incident/change process. Never delete shared infrastructure to complete cleanup.

Primary references: [AWS runtime security and MMDSv2](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-security-best-practices.html), [MMDSv2 troubleshooting](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-troubleshooting.html), [VPC networking](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html), [VPC API and service-managed S3 rollout](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_VpcConfig.html), [AgentCore runtime invocation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html).
