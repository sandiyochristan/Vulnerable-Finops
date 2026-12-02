# FinOps Enterprise project tracker

The requested scope is defined in `../sources/finops-master-prompt.md`. Status is based on implemented code and tests, not architectural intent. This tracker must be updated as changes are validated.

## Initial slice status

| Workstream | Status | Notes |
| --- | --- | --- |
| AP and payment APIs | Local slice implemented | SQLite-backed vendor and purchase order workflows, optional invoice-to-PO matching, duplicate checks, approvals and simulated payments. PO linkage is optional, demo identity headers are forgeable and backend audit is mutable. See `backend/README.md`. |
| Local employee interface | Local slice implemented | Payment, invoice, vendor and purchase-order client; local browser and API-backed tests exercise the AP workflow. Demo identity remains forgeable. See `frontend/README.md`. |
| Agent orchestration | Local foundation implemented | Deterministic in-process delegation and an optional Bedrock proposal planner tested with a stub; no live Bedrock or trusted user identity. See `orchestration/README.md`. |
| Document retrieval | Local experiment implemented | Synthetic document ACLs and opt-in bypass test; not integrated with runtime, embeddings or a model. See `knowledge/README.md`. |
| Audit evidence | Local prototype implemented | Manually imported synthetic events and a verifiable hash chain; requires independently protected checkpoints and does not capture events automatically. See `audit/README.md`. |
| AgentCore runtime and MCP | Local foundation implemented | HTTP runtime, local stdio MCP finance tools, and a separately tested JWT verifier. The verifier is not wired into the runtime; AWS-mode finance actions fail closed and no authenticated backend is active. Image build and AWS deployment were not validated. See `agentcore/README.md`. |
| DVAP | Linked local scenario | An isolated-process harness compares default and stale-approval modes against the unmodified upstream synthetic banking lab. The harness forwards simulated transfers; FinOps does not call DVAP directly. Container deployment remains unverified. See `dvap/README.md`. |
| Runtime infrastructure | Scaffold and blocked preflight | An offline lifecycle simulation and guarded boto3 adapter prototype have tests, but the adapter refuses all AWS calls and is not a deployable provider. Private VPC mode and deploy/teardown remain blocked; end-to-end identity and live AWS verification remain unresolved. See `infrastructure/DEPLOYMENT.md`. |
| Scenario control | Local CLI implemented | Two synthetic scenarios support secure runs and explicit vulnerable-mode comparisons with machine-readable export; no control-center UI or complete catalog. See `lab/README.md`. |
| Local integration | Smoke test passed | Live loopback bridge to finance API and a simulated approval/execution flow; `test-results/integration-smoke.json`. It does not validate browser or AWS. The separate DVAP harness has its own report. |

## Enterprise scope not yet delivered

- Enterprise login, Cognito or enterprise identity, verified employee-to-agent identity propagation, full organizational hierarchy, temporary grants and delegated access.
- Complete accounts payable and receivable, vendors, customers, invoice matching and duplicate detection, procurement, general ledger, accounting periods, reports and full finance CRUD; the current invoice API covers only a basic independent workflow.
- Complete sensitive-transition approval coverage, configurable risk and thresholds, rejection, escalation, expiry, delegated approvals and transaction-wide concurrency controls.
- All requested specialized agents, natural-language model workflows, model access, multi-agent collaboration, agent memory and knowledge retrieval.
- Authenticated, remotely deployable MCP server, agent-specific tool authorization and cross-server integration; the existing MCP server is an unauthenticated local demo only.
- Configurable vulnerability control center, all scenario implementations, isolated toggles for each vulnerability and framework-compatible evidence export.
- Hardened deployment, private networking, service authentication, managed database, migrations, backups, secret handling, central tamper-resistant audit, infrastructure-as-code, monitoring, AWS teardown and independently verified deployment.
- Full unit, integration, browser end-to-end, security, race, cloud and acceptance test suites.

Local demo identity and SQLite audit do not constitute production-grade authentication or tamper-resistant audit. Absence of real banking and email integration is an intended safety boundary, not missing connectivity to be added.
