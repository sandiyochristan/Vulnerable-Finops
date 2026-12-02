# Local synthetic knowledge retrieval

This is an in-process, local-only document access-control experiment. It stores synthetic documents and access lists in an explicitly selected SQLite file and performs case-insensitive substring search across authorized title and content. There is no HTTP listener, model invocation, embedding, vector database, semantic search, chunking, or retrieval-augmented generation. It is not integrated into the backend API, MCP, or orchestration execution. No AWS functionality is asserted.

## Safety and identity

Use disposable local storage and **synthetic data only**. The built-in fixtures are synthetic. Custom ingestion requires `synthetic_only=True`, an attestation by the calling local process, not an automatic check. A privileged local caller can read or modify the database directly, and SQLite is neither encrypted nor a tamper-resistant audit store. Protect and delete database, WAL, and SHM files after use. This library is not suitable for secrets or production data. It does not accept URLs or read files from document content.

User names and roles mirror the local backend `USERS`; agent names mirror orchestration `AGENTS`. The knowledge module assigns demonstration-only department labels and local document scopes. The caller supplies the user and agent names: those names are forgeable assertions, not credentials, and no delegation chain is verified. The backend's `X-User` is likewise not authentication. Do not present this as an authenticated identity bridge or expose it through a network service. A real integration must receive verified employee identity, verified agent identity and scoped delegation through a trusted service boundary, before applying resource checks.

In the default mode each requested document must be within the fixed agent department and document scope, have an agent ACL, match the user's department, and have both explicit user and role ACL entries. All checks happen before the matching query reads title or content. Callers must supply a nonempty list of document IDs and a query; scopes can narrow but cannot expand an agent's fixed allowlist. Changing `AGENT_SCOPES` is a privileged code/configuration change. Existing document IDs cannot be overwritten by ingestion. Access denials and nonexistent IDs yield the same empty result; privileged local audit records authorization decisions, not document contents or queries. The audit is mutable and is not a full access-monitoring system.

Results are structured data with `trust: untrusted_document_data`; document text is returned verbatim and is never interpreted or executed by this module. A downstream model or agent must preserve this data/instruction boundary and independently authorize all actions. This library cannot guarantee the behavior of a downstream consumer.

## Tests and evidence

Install the existing backend test dependencies, then from the workspace root:

```sh
python -m pytest -q finops/knowledge/test_knowledge.py
python finops/knowledge/scenario.py --include-vulnerable
```

The scenario creates temporary databases and writes `knowledge/test-results/knowledge-scenario.json` with machine-readable results. With `--record-knowledge`, it also writes comparison rows to the Qualia knowledge table. Without `--include-vulnerable`, only the default secure mode runs. For ingestion and use within an isolated process, instantiate `KnowledgeStore` with an explicit disposable SQLite filename, call `ingest(document, synthetic_only=True)` and then `retrieve(user=..., agent=..., document_ids=[...], query=...)`; close the store afterwards. The fixed `AGENT_SCOPES` determines which document IDs are retrievable, including for custom documents.

## KNOWLEDGE-001: opt-in user-ACL bypass

- **Affected component:** local document retrieval.
- **Impact:** a synthetic user can retrieve a scoped document outside their department or explicit user/role ACL if the selected agent can access it.
- **Preconditions:** isolated local process explicitly constructs `KnowledgeStore(..., lab_bypass_user_acl=True)`; the user, agent, document ID and query are known, and the agent's independent scope and document ACL allow access.
- **Demonstration:** synthetic requester `alice` uses `review_agent` to retrieve `treasury-plan`. Default mode denies access; opt-in mode returns it. The same request using `payment_agent` remains blocked by its agent scope.
- **Expected secure behavior:** require both initiating-user authorization and agent authorization against every document before content is read.
- **Actual vulnerable behavior:** department, user and role predicates are bypassed while the agent predicates remain in force.
- **Remediation:** remove the bypass and enforce verified identity and authorization at the trusted retrieval boundary. The opt-in implementation is for isolated synthetic tests only.
- **Evidence:** run the scenario above; it exports mode, outcome and authorization decision, without document content. Tests cover persistence, input validation, individual ACL predicates, scoped retrieval, the default and opt-in outcomes, and exact treatment of the poisoned document as inert data.

The scenario models a retrieval bypass, not an executed prompt-injection attack. It intentionally does not run a model or demonstrate downstream compliance with the poisoned content.
