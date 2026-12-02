# AgentCore runtime API and infrastructure support

## Result

The private runtime is **not deployable from this stack**. The existing hard VPC precondition and blocked launcher remain unchanged. The API can update and read MMDSv2, but the inspected stock Terraform and CloudFormation runtime resources do not provide a lifecycle-managed setting for it. The available S3 gateway behavior differs between older and newer runtimes, so a missing or null field must not be treated as proof of isolation.

This is an offline documentation and provider-schema inspection as of 2026-12-02. No AWS runtime, identity, network, region rollout or effective permissions were tested. No code was added that changes a runtime in AWS. There is no conclusion here that a custom provider could not be built; it is a design candidate requiring implementation, review and real integration testing.

## Official API behavior

- [CreateAgentRuntime](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_CreateAgentRuntime.html) documents artifact, role and network fields, but does not list `metadataConfiguration` as a create input. Its request syntax includes the network S3 field, while the more specific [VpcConfig](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_VpcConfig.html) page says including `requireServiceS3Endpoint` on create is rejected. Follow the narrower explicit prohibition; do not send it on create.
- [UpdateAgentRuntime](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_UpdateAgentRuntime.html) accepts `metadataConfiguration.requireMMDSV2`; its API reference lists `agentRuntimeArtifact` and `roleArn` as required update inputs. AWS's [troubleshooting example](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-troubleshooting.html) illustrates a metadata-only call, so a future implementation must test the actual API/SDK contract rather than assume either documentation example safely preserves other fields. It must wait for completion, preserve intended settings and handle failed or concurrent updates. AWS says runtimes without MMDSv2 cannot be invoked and enabling it affects new invocations, not existing sessions.
- [GetAgentRuntime](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_GetAgentRuntime.html) returns both `metadataConfiguration.requireMMDSV2` and `networkConfiguration.networkModeConfig.requireServiceS3Endpoint`. A read can inspect the reported fields, but the API reference does not give defaults for missing values or prove network isolation.
- The [VpcConfig](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_VpcConfig.html) API says pre-rollout runtimes retain the service-managed S3 gateway by default and only those runtimes support setting `requireServiceS3Endpoint=false` on update. Runtimes created after the rollout do not include that gateway and reject this field on update. The gradual rollout begins May 5, 2026, but this work did not establish the status of any account or region. Runtime startup also needs S3 access through the customer's network once the managed gateway is removed.

## Inspected infrastructure providers

| Interface | MMDSv2 | Service-managed S3 control | Result |
| --- | --- | --- | --- |
| Pinned HashiCorp AWS 6.47.0 | No runtime metadata field in installed schema | No field in installed VPC schema | Cannot enforce the required settings |
| HashiCorp AWS 6.74.0 | No MMDSv2 field in inspected runtime schema | `require_service_s3_endpoint` is `computed` only | Read-only visibility is not lifecycle control |
| HashiCorp AWSCC 1.111.0 | No matching field in inspected runtime schema | No matching field in inspected runtime schema | No declarative support established |
| [CloudFormation Runtime](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-bedrockagentcore-runtime.html) and [VpcConfig](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-properties-bedrockagentcore-runtime-vpcconfig.html) | Runtime reference does not list metadata configuration | VPC reference lists security groups and subnets, not this setting | Switching to CloudFormation/CDK or AWSCC alone does not resolve the gap |

The recent Terraform versions above were installed only into an isolated temporary provider cache. They did not replace the pinned provider or the configuration lockfile. The [CDK CfnRuntime](https://docs.aws.amazon.com/cdk/api/v2/docs/aws-cdk-lib.aws_bedrockagentcore.CfnRuntime.html) properties also omit runtime metadata configuration; generic CloudFormation resource metadata is a different feature. Provider versions evolve, so re-check exact schemas before making a future decision.

To reproduce the schema inspection without touching this stack's lockfile, create a separate temporary Terraform root containing `required_providers` for `hashicorp/aws` and `hashicorp/awscc`, run `terraform init -backend=false` there, record the selected versions, and pipe its schema JSON into the checked-in utility:

```sh
terraform -chdir=/path/to/separate-schema-root providers schema -json \
  | python finops/infrastructure/provider_schema_probe.py
```

`provider_schema_probe.py` reports field paths and the provider's required, optional or computed flags where present. Its offline unit tests run with `python -m unittest discover -s finops/infrastructure/tests -p 'test_provider_schema_probe.py' -v`. The tool detects matching field names, not functional service behavior, and does not prove isolation.

## A possible lifecycle-managed design, not an implementation

The [offline lifecycle prototype](RUNTIME-LIFECYCLE.md) explores a subset of these transitions with an in-memory simulator only; it is not a provider or AWS client and does not change the deployment conclusion.

A full custom Terraform provider or provisionable CloudFormation registry resource could own the runtime as a single authoritative resource rather than modifying a runtime also managed by another resource. On create it would create the runtime, wait for it, set MMDSv2 using the actual supported update contract, read back and verify settings, and keep invocation denied throughout the window. On read/refresh it would surface actual metadata and applicable S3 state; on update it would reconcile the complete intended runtime configuration without dropping fields, determine which S3 operation the service supports, read back the result, and fail safely on errors or ambiguity. On delete it would deny invocation, clean up sessions and runtime, wait for service cleanup, and leave separately managed networks intact. It would need stable resource IDs, idempotency, bounded retries, state locking, no secrets in state or logs, failure recovery and least-privilege permissions.

This is not continuous isolation by itself: Terraform refresh and CloudFormation drift checks run only when triggered, and control-plane IAM changes or VPC routes can drift between checks. Independent monitoring and an enforced deny or equivalent control are needed so detected or uncertain drift disables invocation. A plain one-time `UpdateAgentRuntime`, `local-exec`, or a CloudFormation custom-resource callback that runs only when properties change cannot establish ongoing reconciliation. A custom callback also has its own lifecycle and must return responses to CloudFormation; a private provider resource with explicit read semantics is a different design. Avoid multiple resources silently racing to own overlapping runtime settings.

Before enabling any future implementation, test create/update/read/delete, replacement, concurrent updates, failures, retries, drift, authorization gating and cleanup against the actual AWS API in an approved disposable account. Test both S3 rollout cases or obtain authoritative account/region-specific evidence, including ambiguous/null results. Independently audit and test network routes, endpoint policies, IPv4/IPv6, metadata access and authorized versus unauthorized invocation; define a secure downstream identity contract. Until then, retain the Terraform VPC gate and blocked launcher. A caller-provided assertion or successful mock cannot replace these checks.
