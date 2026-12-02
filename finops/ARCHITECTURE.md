# FinOps Enterprise: architecture and threat boundaries

## Scope and status

This repository is an incremental security-testing implementation, not a finished enterprise finance system. The authoritative scope and acceptance criteria are in `../sources/finops-master-prompt.md`; see `PROJECT_TRACKER.md` for the implementation and validation status. No real payment rails, banking accounts, corporate messages, or financial records belong in this environment.

## Intended architecture

```text
Human employee -> authenticated application gateway -> finance API
                                              |-> policy and approvals -> ledger (persistent)
                                              |-> audit and evidence storage
                                              |-> agent orchestration -> scoped tools -> finance API
Security tester -> isolated lab controls -> vulnerable implementations -> evidence
                              ^
                              | DVAP platform and selected lab services
AgentCore Runtime -> authorized finance tool integration -> finance API
```

This is a target architecture, not a representation that all components already exist. The local implementation and AgentCore adapter must be assessed independently. AgentCore is a hosting boundary; it does not itself authorize a finance transaction or prove the identity of the initiating employee. The finance service must enforce authorization, approval and separation of duties for every action. Preserve an initiating subject, agent identity, delegation chain and correlation identifier across trusted boundaries; do not derive these from an untrusted prompt or request field.

## Threat model and isolation

- Local synthetic identities and any demonstration headers are not authentication. Do not publish the local service or use its identities in AWS.
- Separate a dedicated, disposable AWS lab account from real environments. Never route laboratory agents or tools to real systems or secrets. Deny unintended egress and metadata-service access using tested network controls, not application prompts alone.
- A deliberately vulnerable path must be explicitly enabled, restricted to a lab and independently testable against a secure comparison. Never expose it on a public endpoint or put cloud-level misconfigurations into shared or production infrastructure.
- Validate the authenticated employee at a trusted gateway and independently authorize each employee, agent, operation and resource. Runtime IAM authorization proves a caller can invoke a runtime, not automatically which employee requested a finance action.
- Approval must bind an immutable transaction version, include distinct people where required, and be re-evaluated after material changes. Use transactional database operations and idempotency to prevent concurrent approval/execution races and duplicate payment simulation.
- Treat document content, email, model output, tool descriptions and tool responses as untrusted data. A model suggestion never authorizes a sensitive mutation.
- Audit should distinguish intent, decision, approval and execution, without logging credentials or sensitive bank details. A local SQLite audit table is not tamper resistant; durable immutable centralized logging requires a separate implementation.
- The local lab is for synthetic test data only. A working lab path is not evidence of secure production deployment.

## Deployment target

A future isolated deployment can use an authenticated application/API boundary, private persistent database, constrained IAM roles, KMS/Secrets Manager, centralized CloudTrail and application logs, and an AgentCore Runtime with an independently secured downstream connection. Networking, user authentication, database migrations, backup/restore, secrets, audit integrity, infrastructure provisioning and teardown must all be implemented and validated before calling that deployment ready. DVAP should be operated as a separately isolated security lab with its own credentials and network boundary, never integrated by giving an untrusted lab unrestricted service or cloud access.

AWS references: [AgentCore Runtime HTTP serving](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html) and [Runtime inbound authorization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-oauth.html).
