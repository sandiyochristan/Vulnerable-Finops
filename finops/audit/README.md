# Synthetic audit ledger

This is a standalone, local Python/SQLite ledger for **synthetic data only**. It does not connect to the finance backend or orchestration automatically. Operators explicitly copy supported events into a separate ledger after they occur. This does not establish complete, durable, centralized or production-grade audit coverage. It does not contact AWS or any external service.

## Integrity and limitations

Each entry has an integer sequence, previous SHA-256 hash, validated event and SHA-256 entry hash. The entry hash covers the canonical UTF-8 JSON of `event`, `previous_hash` and `sequence`; JSON has sorted keys, compact separators, ASCII escapes and no non-finite numbers. The initial previous hash is 64 zeroes. Verification checks all entries, their schemas, order and links. SQLite triggers prevent ordinary updates/deletes through SQL; one `BEGIN IMMEDIATE` transaction verifies and appends each batch. Concurrent cooperating writers to one local SQLite file are serialized. Each append currently verifies the full history, so this is not designed for large ledgers.

**A hash chain alone does not prove history is authentic or complete.** Anyone able to alter the database can drop triggers, truncate it, replace it or recompute every hash. A checkpoint must be captured independently, at a trusted time, and protected outside the ledger. `verify --checkpoint` compares the **entire current head** to the saved `{"sequence": ..., "hash": ...}` JSON object. This detects a change relative to that exact checkpoint, including replacement or truncation, but it rejects legitimate later appends too. Verify each trusted head before establishing a new checkpoint; this prototype has no checkpoint signing, storage, independent timestamp, key management or automated anchoring. A malicious or compromised writer can also create false events before they are checkpointed. The implementation does not establish filesystem durability, recovery after power loss, hostile-writer isolation, network-filesystem safety, or external audit compliance.

The schema is a strict allowlist of synthetic identities, known operations, IDs, fixed enumerations and timezone-aware timestamps. Unknown fields and arbitrary messages, bodies, credentials, beneficiary names, memo values and bank details are rejected rather than copied. This is not a general-purpose secret detector: valid-looking IDs, timestamps or UUIDs can still encode sensitive information. Do not supply real identifiers, payment information, secrets or untrusted external data. Rejections and exceptions should not be forwarded with input payloads to logs.

## Import an existing synthetic backend snapshot

From the workspace root, using a new ledger and a canonical UUID assigned to that particular backend database generation:

```sh
python finops/audit/ledger.py /tmp/synthetic-ledger.db import-backend /tmp/synthetic-backend.db 12e80bc7-9781-42a6-af01-b4e1436cc1c1
python finops/audit/ledger.py /tmp/synthetic-ledger.db export > /tmp/synthetic-audit-export.json
python finops/audit/ledger.py /tmp/synthetic-ledger.db verify
python -m unittest discover -s finops/audit -p 'test_*.py' -v
```

The import opens the source in SQLite read-only mode, selects the `audit` rows in ID order in a consistent read transaction, validates them all, then appends them in one separate ledger transaction. No backend code or records are modified. A missing source fails instead of being created. Use a different UUID after a source database is recreated or reset; the UUID is supplied by the operator and is not proof of origin. Identical rows under the same source UUID and row ID are skipped on reimport; a changed existing row fails the whole import. An unsupported action or detail field also fails the whole batch. Source-row deletions, missing events, database substitution and edits that happened before the first import are not detected. The source read and ledger append are separate transactions, not atomic with backend writes. A snapshot is not a live feed, and import order reflects record ID, not necessarily cross-system event time.

Backend records identify their supplied source UUID and backend record ID. The backend's synthetic identity is impersonable; rejected requests are not in its audit table. The backend does not record the orchestration correlation ID or delegation chain. This adapter does not infer either and cannot prove whether separate workflow and backend events refer to the same request. If another backend agent changes its audit vocabulary, import fails closed until the allowlist is reviewed and tests updated.

To use a previously saved trusted checkpoint, put the exact JSON object returned by `verify` in an independently protected file and run:

```sh
python finops/audit/ledger.py /tmp/synthetic-ledger.db verify --checkpoint /path/to/trusted-checkpoint.json
```

`verify` and `export` open an existing ledger read-only and fail if it is missing. `export` verifies before printing a self-contained JSON object containing the entries and current head. Its embedded head is not independently trusted. Portable exports can be checked with `verify_export(document, checkpoint=trusted_head)` from `ledger.py`; a missing `checkpoint` argument checks only internal consistency.

## Capture a workflow trace explicitly

From `finops/audit`, code with a `Workflow` instance can append trace snapshots, one event at a time or as a single batch:

```python
from ledger import Ledger, workflow_event

ledger = Ledger('/tmp/synthetic-ledger.db')
ledger.append_many(workflow_event(event) for event in flow.trace)
checkpoint = ledger.export()['checkpoint']
```

`flow` is an already-created local `Workflow`. Trace events retain the synthetic requester, agent, delegation chain, operation, decision, status and local correlation ID. The workflow trace is volatile and mutable before copying; calling this repeatedly appends duplicates. These are process claims, not independently authenticated identities or evidence of human participation. Capturing a trace is not transactional with the workflow or backend mutation. Failures or crashes between actions and copying can leave events absent. The append operation verifies the current chain, but without an independently trusted checkpoint cannot detect a maliciously recomputed history.

The tests exercise ordinary local SQLite/thread concurrency, append and portable verification, alteration, reordering, deletion, checkpoint mismatch, strict field validation, idempotent imports, and a synthetic API-to-backend database import. See `test_ledger.py` for the exact coverage; none of these tests establishes AWS deployment or production security.
