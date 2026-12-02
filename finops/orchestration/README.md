# Local deterministic orchestration

This is an **in-process synthetic demo**, not an autonomous agent platform, production identity system, or secure multi-tenant implementation. Agent names are fixed policy labels; the deterministic core does not call a model, while the separate optional planner can call Bedrock. It uses the sibling finance API's synthetic accounts and local `X-User` header, which is forgeable. Never expose it, enter real financial data or credentials into the demo, connect it to payment rails, or use it with untrusted tenants or as a production/AWS deployment.

## Run

Install the sibling `backend/requirements.txt`. Start a disposable backend from the workspace root in a separate terminal:

```sh
cd finops/backend
FINOPS_DB_PATH=/tmp/finops-orchestration-demo.db python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

With that backend running, from the workspace root:

```sh
cd finops/orchestration
python demo.py --port 8000
```

This creates and submits a synthetic payment, reads it for review, prints the in-memory trace, and **stops before approval or execution**. It mutates the selected backend database; use only a throwaway database. Stop the backend before removing its SQLite database and associated WAL/SHM files. Tests create a separate disposable backend themselves:

```sh
cd finops/orchestration
python -m unittest -v
```

## Optional natural-language proposal planner

The deterministic demo above needs no model. The separate planner in `planner.py` can call Amazon Bedrock Converse to translate a synthetic natural-language request into a proposed draft or draft-and-submit action. This integration has **not been tested against AWS**. The user's request is sent to AWS and an invocation can incur charges. Use synthetic text only. The planner has no model-supplied tool calls, approval or execution capability. An LLM can misunderstand the request, including the amount or whether submission was intended; the reviewer must check every displayed field and action.

To try it, install `python -m pip install -r requirements-planner.txt`, and supply AWS credentials through the normal SDK credential chain, an accessible region, and a model or inference profile enabled for Converse with permission for `bedrock:InvokeModel`. Model availability, permissions and cost depend on the AWS account and region. Do not put credentials in the request or command line. With the local disposable backend already running, from `finops/orchestration`:

```sh
python plan_demo.py --region YOUR_AWS_REGION --model-id YOUR_MODEL_ID --request 'Create a draft payment to Example supplier for 1234 cents USD'
```

This is interactive: it displays the normalized proposal, requester and workflow ID, then requires typing the exact `APPROVE <digest>` string shown. Anything else or EOF cancels without a finance action. The digest covers the precise normalized proposal, local requester and workflow ID. Treat it as a binding aid, **not** a credential, proof of a human, or independently enforceable authorization. Only a cooperating local caller uses this confirmation; untrusted code could call the backend or the Python methods directly. The schema accepts only `create_payment` and `create_and_submit`; unknown fields, identities, approval and execution proposals, malformed JSON and incomplete model responses fail closed. No action is taken by the model call itself. A caller must review and explicitly confirm each proposal before `execute_confirmed` delegates to the existing scoped agents and backend. Execution of create and submit is not atomic. Inspect backend state after a failure or timeout before any retry. The backend can also deny an action.

Planner tests use a mock Converse client and, when boto3 is installed, an SDK-stubbed Converse request and response with no network call; the backend integration test exercises the confirmed proposal against the disposable local backend, not AWS. Run all tests with `python -m unittest -v` in this directory. AWS connectivity, model behavior and prompt-injection resistance are not established by these tests.

## API and workflow

- `Workflow(LoopbackBackend(port), "alice", max_steps=20, max_depth=3)` starts one in-memory workflow. The requester is a synthetic backend identity, separate from agent names and a correlation ID. The transport only targets `127.0.0.1` and rejects redirects and proxies.
- `flow.root` is a local grant. `flow.delegate(grant, target, tools)` follows a fixed graph: coordinator can delegate to request or review; request can delegate to payment. The requested nonempty tool set must be a subset of both the parent grant and target agent's allowed tools. Children can narrow, not widen, a grant; depth and step limits bound this path.
- `flow.call(grant, action, payment=..., payment_id=...)` supports `create`, `submit`, and `read` according to the grant. Creation binds the workflow to its returned payment ID; later calls must use that ID. The review agent is read-only. The backend receives the same requester (`alice`) for each agent action and independently enforces its role and state rules.
- `flow.human_approve("bob", payment_id=id)` and a separate `flow.human_approve("carol", payment_id=id)` demonstrate explicit approval steps for the two synthetic roles; the backend decides whether each is valid. This is a direct caller action, outside the agent tool set. **Nothing verifies that a human called it or that a human reviewed a particular version.** Applications must supply real authentication, explicit consent, version binding and authorization before any real use. Agents cannot call approval through `flow.call`, and execution is not implemented here.
- `flow.trace` returns copies of in-memory events with correlation ID, original requester, acting agent and delegation chain for agent steps, distinct synthetic actor for explicit approval, operation, decision, failure reason and backend status. Payment fields and backend bodies are not stored in trace events. The originating requester in this trace is local process metadata; it is not transmitted as independently verified identity to the backend.

The step count includes successful and denied delegation, tool, and explicit-approval attempts. Depth is the number of delegation edges. Once exhausted, further calls are denied; denials themselves are still appended to the in-memory trace. Network requests have a five-second socket timeout and a 1 MiB response limit. These are local safeguards, not total runtime or memory guarantees. Use a single thread per workflow; concurrent calls and persistence/resumption are unsupported.

## Trust and operational limits

All objects and grants are in the same Python process. A malicious caller can access or modify internal state or invoke the backend independently; the grant checks are behavioral guardrails for a cooperating local caller, not a security boundary. The backend's synthetic `X-User` values can be impersonated. No verifier proves a requester or approver's identity or intent, and calling `human_approve` does not establish human participation. The trace is mutable, volatile and not tamper-evident; backend audit is separate and does not contain the orchestration correlation ID or delegation chain. Neither represents centralized, complete or durable audit. A timeout or invalid response after creation can leave a payment in the backend without a bound local ID, so inspect the backend before retrying; no idempotency or automatic recovery is provided. Backend approval version handling applies independently, but this demo does not bind an approval to a human-reviewed version. Test results do not establish AWS deployment, network isolation, production authorization, concurrency safety or resistance to malicious agents.
