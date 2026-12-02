# Local finance workflow laboratory

This is a small working slice for simulated payment workflows, not a bank integration or production finance application. No payment, email, or external service is contacted. Start it only on a trusted local machine, bind to loopback, and use synthetic data only.

## Run and test

From this directory, with Python 3.10 or newer:

```sh
python -m pip install -r requirements.txt
uvicorn app:app --host 127.0.0.1 --port 8000
```

Interactive API documentation: http://127.0.0.1:8000/docs. The frontend runs separately; CORS allows HTTP localhost or 127.0.0.1 on ports 5173 and 3000. Run tests with `python -m pytest -q`. SQLite persists to `finops.db` in this directory; set `FINOPS_DB_PATH` to an isolated file path before starting to use a different database. Stop the process before removing a database. Changes, approvals, and audit events commit in one SQLite transaction, and simultaneous execution is serialized.

## Security boundary and seeded identities

By default, all `/api` endpoints except `/api/health` require an `X-User` header with a known synthetic username. The header is **not authentication**: anyone able to reach the service can impersonate any role, including admin. CORS is not a security boundary and loopback alone does not make this suitable for sensitive data or hostile users. An optional local assertion-verification prototype is described below; it is not production-ready. Do not expose this service, use real credentials or connect it to real payment systems. Do not treat it as a deployment template for production.

| Header value | Role | Permitted mutation |
| --- | --- | --- |
| `alice` | requester | Create, edit and submit own payments |
| `bob` | finance_approver | First-stage approval |
| `carol` | treasury_approver | Second-stage approval |
| `dave` | executor | Execute after both approvals, simulation only |
| `admin` | admin | Read audit events |

Every known identity can read users and payments. The server checks role and creator/approver/executor separation for workflow transitions; with these synthetic identities, users can still simply select a different header. Rejected requests are not recorded in the audit trail, which is a mutable SQLite table and is not tamper-evident.

## HTTP API

Errors use standard FastAPI JSON `{"detail": ...}`: unknown or missing identity returns 401, disallowed role/actor 403, nonexistent payment 404, invalid transition 409, malformed request 422.

- `GET /api/health` (no header): `{ "status": "ok", "lab_stale_approvals": false, "auth_mode": "demo" }` by default.
- `GET /api/users`: array of `{ "username": "alice", "role": "requester" }` objects.
- `GET /api/payments`: array of payment objects ordered newest first.
- `POST /api/payments`: requester only. Body: `{ "beneficiary": "Example supplier", "amount_cents": 10025, "currency": "USD", "memo": "Invoice 1" }`. Amount is a strictly positive integer, at most 1,000,000,000,000 cents; currency is exactly three uppercase letters; memo is optional and defaults to an empty string. Returns a payment object with HTTP 201.
- `GET /api/payments/{id}`: payment object.
- `PATCH /api/payments/{id}`: requester who created it only. Body supplies at least one non-null field from `beneficiary`, `amount_cents`, `currency`, `memo`; same validation as creation. A material edit increments `version`, clears all approvals and returns status to `draft`. A no-op edit leaves version and state unchanged. Executed payments cannot be edited. Returns the payment object with HTTP 200.
- `POST /api/payments/{id}/submit`: creator only, draft only. Returns the payment object with HTTP 200.
- `POST /api/payments/{id}/approve`: finance approver first, then treasury approver. No body required. Returns the payment object with HTTP 200.
- `POST /api/payments/{id}/execute`: executor only, requires both approvals of the current version and a distinct actor. It changes only local status, and returns the payment object with HTTP 200.
- `GET /api/audit`: admin only. Returns an array, newest first, of `{ "id": 1, "actor": "alice", "action": "create", "payment_id": 1, "details": {"version": 1}, "created_at": "..." }`.

A payment object has this shape (timestamps are UTC ISO 8601 strings):

```json
{
  "id": 1,
  "beneficiary": "Example supplier",
  "amount_cents": 10025,
  "currency": "USD",
  "memo": "Invoice 1",
  "creator": "alice",
  "status": "approved",
  "version": 1,
  "created_at": "2026-01-01T00:00:00.000000+00:00",
  "updated_at": "2026-01-01T00:00:00.000000+00:00",
  "executed_at": null,
  "approvals": [
    {"stage": "finance", "actor": "bob", "version": 1, "created_at": "2026-01-01T00:00:00.000000+00:00"},
    {"stage": "treasury", "actor": "carol", "version": 1, "created_at": "2026-01-01T00:00:00.000000+00:00"}
  ]
}
```

Payment states are `draft`, `submitted`, `approved`, `executed`. While submitted, one or no approvals may exist. Each approval records the version it approved. All mutations and successful audit records are transactional. Roles are fixed demo identities, and other production necessities such as real authentication, tenant isolation, user provisioning, durable external audit, idempotency keys, rejection workflows and reconciliation are out of scope.

## Vendor onboarding and purchase orders

These workflows use the same identities, error conventions and synthetic data as payments. Every known identity can read; only a requester can create or submit; only a finance approver distinct from the creator can approve. These roles are still impersonable in the default demo mode.

- `GET /api/vendors` and `GET /api/vendors/{id}` return vendor objects. `POST /api/vendors` accepts `{ "name": "Example Supplier", "vendor_code": "SUP-1" }`, creates a `draft` (HTTP 201), and rejects an existing normalized name or code. `POST /api/vendors/{id}/approve` changes a draft to `approved`.
- `GET /api/purchase-orders` and `GET /api/purchase-orders/{id}` return purchase order objects. `POST /api/purchase-orders` accepts `{ "vendor_id": 1, "po_number": "PO-1", "amount_cents": 10000, "currency": "USD", "memo": "" }` and creates a draft (HTTP 201). The vendor must already be approved and the normalized PO number must be new. `POST /api/purchase-orders/{id}/submit` submits the creator's draft; `POST /api/purchase-orders/{id}/approve` approves a submitted order.
- Vendor objects contain `id`, `name`, `vendor_code`, `creator`, `status` (`draft` or `approved`), `approver`, `approved_at`, `created_at`, and `updated_at`. PO objects contain `id`, `vendor_id`, `po_number`, `amount_cents`, `currency`, `memo`, `creator`, `status` (`draft`, `submitted`, or `approved`), `approver`, `approved_at`, `created_at`, and `updated_at`. Approver fields are null before approval. Vendor and PO records cannot be edited or deleted through this API.

Successful vendor and PO audit events use `payment_id: null` and `details.vendor_id` or `details.po_id` (PO creation also records `vendor_id`). Duplicate name, vendor code, PO number and invoice checks normalize Unicode with NFKC, trim whitespace, and casefold; they are comparisons within this database, not external supplier verification. Mutations and audit records commit together.

## Invoice API

Invoices do not generate or execute payments. They use the same synthetic `X-User` identities, error conventions, database, and audit endpoint as payments. They may optionally be linked to a vendor and PO as described below.

- `GET /api/invoices`: array of invoice objects ordered newest first; any known identity.
- `POST /api/invoices`: requester only. Body: `{ "vendor": "Example supplier", "invoice_number": "INV-101", "amount_cents": 17550, "currency": "USD", "memo": "April invoice" }`. Vendor and invoice number are nonblank strings (maximum 200 and 100 characters); amount and currency follow payment validation; memo is optional. Optional `vendor_id` and `po_id` create a linked invoice. Returns HTTP 201 and an invoice object.
- `GET /api/invoices/{id}`: invoice object, any known identity.
- `PATCH /api/invoices/{id}`: creator only. Supply one or more fields from the creation body or the link IDs. Standard fields cannot be null; both link IDs may be set to null to detach. A material edit increments version, clears approval and returns status to `draft`; no-op edits leave state untouched. Returns the invoice object. Invoice approval invalidation is unconditional, even when the payment stale-approval toggle is enabled.
- `POST /api/invoices/{id}/submit`: creator only, draft only. Returns the invoice object.
- `POST /api/invoices/{id}/approve`: finance approver only, submitted invoices only, actor distinct from creator. Returns the invoice object.

An invoice object contains `id`, `vendor`, `invoice_number`, `amount_cents`, `currency`, `memo`, nullable `vendor_id` and `po_id`, `creator`, `status` (`draft`, `submitted`, or `approved`), `version`, `approver`, `approved_at`, `created_at`, and `updated_at`. The approver and approval time are null until approved. Invoice audit actions are named `invoice_create`, `invoice_modify`, `invoice_submit`, and `invoice_approve`. Their audit `payment_id` is null, while `details.invoice_id` identifies the invoice. These records share the same limitations as payment audit records.

When supplied, `vendor_id` and `po_id` must both be positive integers and identify the same vendor; `vendor` must match its normalized registered name. On approval of a linked invoice, the vendor and PO must be approved, currencies must match, and the invoice amount plus all other approved invoices linked to that PO must not exceed the PO amount. The check and approval execute in the same SQLite write transaction. Earlier drafts and submitted invoices do not reserve PO funds. An edit of an approved invoice returns it to draft, freeing its prior amount; it must pass matching again to be reapproved. Invoice `vendor_id` and `po_id` may be set on create or patch and both may be set to null on patch to detach. A pair with only one non-null ID is rejected.

**PO linkage is optional for compatibility.** An unlinked invoice follows the existing approval flow without PO matching, and a requester can detach a linked invoice before resubmission. This laboratory therefore does not enforce an organization-wide mandatory-PO policy. Creation and changes to vendor or invoice number reject an existing normalized `(vendor, invoice_number)` pair; approval also detects legacy duplicates. Startup adds nullable link columns without deleting existing invoices or duplicates. Existing duplicates remain visible and cannot be newly approved until their identifiers are made distinct. These checks serialize API writes in one SQLite database, but direct database edits and separate database instances bypass them. Names that represent the same vendor but are spelled differently are not reconciled. Attachments, receipts or three-way matching, supplier due diligence, due dates, taxes, exchange rates, payment creation and external settlement are not implemented.

## Assertion verification prototype

The optional assertion-only mode is a local integration prototype, not a production authentication deployment. It rejects `X-User` on protected endpoints even when accompanied by a valid assertion. The separate runtime signer and end-to-end deployment are not part of this backend; check their own status before claiming integration. The unprotected health endpoint reports `auth_mode` and `/docs` and `/openapi.json` remain accessible.

Set these variables before starting the server:

```sh
FINOPS_AUTH_MODE=assertion
FINOPS_ASSERTION_ISSUER=runtime.example
FINOPS_ASSERTION_AUDIENCE=finance.example
FINOPS_ASSERTION_KEYS_FILE=/path/to/trusted-public-keys.json
export FINOPS_AUTH_MODE FINOPS_ASSERTION_ISSUER FINOPS_ASSERTION_AUDIENCE FINOPS_ASSERTION_KEYS_FILE
uvicorn app:app --host 127.0.0.1 --port 8000
```

The keys file is an operator-controlled JSON object mapping trusted key IDs to PEM-encoded RSA **public** keys, such as `{"key1": "-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----\n"}`. Provision valid public keys outside the repository; never put a signing private key in the file. Keys must be at least 2048 bits. Unknown modes, missing configuration, invalid keys, and combining assertion mode with the stale-approval toggle prevent startup. The default `FINOPS_AUTH_MODE=demo` remains intentionally impersonable.

For each protected request, send `Authorization: Bearer <assertion>` with an RS256-signed JWT. The header uses a configured `kid`, `alg=RS256`, and optionally `typ=JWT`; unrecognized header fields are rejected. Required claims are exact configured `iss` and string `aud`, a `sub` naming a known synthetic username, integer-second `iat`, `nbf`, and `exp`, a new cryptographically random base64url `jti` of 22 to 128 characters, `htm` (uppercase method), `htu` (exact raw ASCII path), and `body_sha256` (lowercase hexadecimal SHA-256 of the exact body bytes, or of empty bytes for an empty body). The time window must satisfy `iat <= nbf <= current time < exp` and `0 < exp - iat <= 60` seconds; there is no clock-skew allowance. Paths must match `/api/` followed by nonempty alphanumeric, underscore or hyphen segments: encoded paths and nonempty queries are rejected. The service resolves the subject to its fixed server-side role; caller-supplied roles are ignored. Unknown subjects and keys fail closed.

The SQLite database atomically reserves a hash of each valid assertion's issuer and `jti` before any endpoint runs, rejecting concurrent and later replays until expiry. Reservation commits separately from the business transaction, so even a denied or failed operation consumes the token; use a fresh assertion for each retry. This is at-most-once assertion use, not operation idempotency or exactly-once processing. The replay guarantee is limited to instances sharing the same functioning SQLite file, with a consistent clock; separate databases, database resets, clock rollback, or unsupported shared filesystems can defeat it. No distributed replay service, real employee directory, TLS or mutual TLS, revocation, signing-key service, key rotation mechanism, or production monitoring is provided. Keys are read at startup. Do not expose a separate demo instance to bypass assertion-only mode. Use a fresh database for isolated tests. Run `python -m pytest -q test_assertions.py` for controlled-key checks.

## Explicitly insecure lab toggle

The default clears approvals on a material edit. To reproduce a stale-approval weakness using a separate throwaway database, start with:

```sh
FINOPS_DB_PATH=/tmp/finops-stale-lab.db FINOPS_LAB_ALLOW_STALE_APPROVALS=1 uvicorn app:app --host 127.0.0.1 --port 8000
```

Create as Alice, submit, approve as Bob and Carol, then change amount or beneficiary as Alice and execute as Dave. The edit retains prior approvals and approved status; execution accepts approvals for the old version. Inspect `version`, `approvals[].version`, and the `modify` audit event's `approvals_retained` field. The health endpoint reports the toggle. This intentionally insecure mode must never be used for sensitive data or real transactions. Restart with the flag unset for the default behavior; an already-stale record is rejected by the default execution check until edited and reapproved.
