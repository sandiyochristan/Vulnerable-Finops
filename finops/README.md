# FinOps Enterprise: initial security-lab slice

This is an incremental implementation of the requirements in `../sources/finops-master-prompt.md`. It is **not** a complete enterprise system and has not been deployed to AWS. The current delivery consists of:

- Persistent local payment and invoice APIs with synthetic identities, draft/submission, approvals, edit/version invalidation, simulated payment execution, and mutable audit records.
- A local web client for payment and invoice workflows.
- An in-process agent delegation demo with scoped tools and trace records, plus an optional Bedrock proposal planner tested with a stub. Neither is a production security boundary; live Bedrock remains unverified. See `orchestration/README.md`.
- A synthetic document retrieval experiment, a manually imported audit ledger and a local scenario runner. See `knowledge/README.md`, `audit/README.md` and `lab/README.md`.
- An AgentCore-compatible HTTP runtime foundation and container recipe. The AWS-mode entrypoint intentionally disables finance actions. A separate loopback-only bridge and local stdio MCP server demonstrate deterministic tool calls against the local API; they are excluded from the container.
- The upstream DVAP AI banking lab, with a local scenario harness that maps simulated FinOps payment execution to a synthetic DVAP transfer. FinOps does not call DVAP directly, and the services keep separate records.
- A deliberately vulnerable stale-approval mode in the local finance API, opt-in only. See the backend documentation for its precise scope.
- Terraform and a read-only deployment preflight for an AgentCore runtime lab. There is no working one-click deploy: private networking, runtime metadata settings and an end-to-end authenticated finance connection remain unverified. See `infrastructure/DEPLOYMENT.md` before considering use.

## Start the local finance UI

Use an isolated machine and synthetic data only. With Python 3.10 or newer, install dependencies once from the workspace root:

```sh
python -m pip install -r finops/backend/requirements.txt
```

Start the local interface and API together with one command:

```sh
FINOPS_DB_PATH=/tmp/finops-demo.db python finops/local_app.py
```

Open http://127.0.0.1:8000 from the same machine. Select `alice` to create a synthetic payment or invoice; use `bob`, `carol` and `dave` for the corresponding demo approval and execution roles. See `frontend/README.md` for the detailed walkthrough and `backend/README.md` for the API, tests and opt-in lab switch. Press Ctrl-C to stop. Once stopped, remove only the disposable database and its SQLite WAL/SHM files if no longer needed. This is a local demo launcher, not the blocked AWS deployment launcher.

**This is not an authentication system.** The local `X-User` header can be forged to impersonate any role. Do not use actual financial information, credentials or production networks, and do not publish either service. The security of AWS deployments is not established by any local test.

## Runtime and DVAP

See `agentcore/README.md` for local invocation, the fixed-actor demo bridge, the container recipe, AgentCore prerequisites and teardown. The runtime finance path fails closed until real identity verification and an authenticated backend integration are built. No LLM model is invoked by the current deterministic router.

See `dvap/README.md` for the exact upstream source and license, isolation requirements, tests and the limits of its separate lab packaging. DVAP's Docker Compose deployment was not validated in this environment. The packaged lab intentionally permits unauthorized synthetic operations; only run it in an isolated disposable environment.

## Testing and scope

Component test commands and prerequisites are in each component README. To reproduce the local integration test, start the backend as above with a disposable database, then start the bridge in another terminal with `cd finops/agentcore && python local_demo.py --actor alice`. From the workspace root, run `python finops/integration_smoke.py --output finops/test-results/integration-smoke.json`. It changes the target database, so use only a throwaway database. Stop both processes afterwards. The script emits a machine-readable JSON report; the checked-in result is from a local verification run. This does not validate an AWS deployment, a real-browser layout, network isolation, all requested threat scenarios, or enterprise functionality.

Read `PROJECT_TRACKER.md` for the current status and missing features, and `ARCHITECTURE.md` for target boundaries and the threat model. An AWS deployment must not use the local synthetic-identity bridge. A complete solution still requires verified employee identity, a secure service integration, full finance modules, a real multi-agent orchestration layer, authenticated and deployable MCP, a configurable lab, infrastructure provisioning and comprehensive acceptance tests.
