"""Local synthetic-only hash-chain ledger, independent of the finance backend."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import sqlite3
from pathlib import Path
from uuid import UUID

GENESIS = "0" * 64
ACTORS = {"alice", "bob", "carol", "dave", "admin"}
AGENTS = {"coordinator", "request_agent", "payment_agent", "review_agent"}
OPERATIONS = {"start", "delegate", "create", "read", "submit", "approve", "execute", "unknown_action", "human_approve"}
REASONS = {"step_limit", "unknown_grant", "invalid_request", "delegation_edge", "depth_limit", "scope_widening", "tool_scope", "invalid_create", "payment_scope", "backend_failure", "invalid_backend_response", "human_or_payment_scope"}
ACTIONS = {"create", "modify", "submit", "approve", "execute_simulated", "invoice_create", "invoice_modify", "invoice_submit", "invoice_approve", "vendor_create", "vendor_approve", "po_create", "po_submit", "po_approve"}
FIELDS = {"beneficiary", "amount_cents", "currency", "memo", "vendor", "invoice_number", "vendor_id", "po_id"}


class AuditError(ValueError):
    """Invalid input, corrupted chain, or a source identity conflict."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def uuid_string(value):
    if not isinstance(value, str):
        raise AuditError("UUID must be a string")
    try:
        parsed = str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise AuditError("Invalid UUID") from exc
    if value != parsed:
        raise AuditError("UUID must use canonical lowercase form")
    return value


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise AuditError("Invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AuditError("Invalid timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AuditError("Timestamp must include a timezone")
    return value


def positive(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def optional_id(value):
    return value is None or positive(value)


def validate(event):
    """Reject unknown fields and free text, rather than trying to redact secrets."""
    try:
        return _validate_event(event)
    except (TypeError, KeyError) as exc:
        raise AuditError("Invalid event value type") from exc


def _validate_event(event):
    if not isinstance(event, dict) or type(event.get("schema")) is not int or event.get("schema") != 1:
        raise AuditError("Invalid event schema")
    if event.get("source") == "workflow":
        keys = {"schema", "source", "timestamp", "correlation_id", "requester", "agent", "chain", "actor", "operation", "decision", "reason", "backend_status", "payment_id"}
        if set(event) != keys:
            raise AuditError("Invalid workflow fields")
        timestamp(event["timestamp"]); uuid_string(event["correlation_id"])
        if event["requester"] != "alice" or event["agent"] not in AGENTS | {None} or event["actor"] not in ACTORS | {None}:
            raise AuditError("Invalid synthetic identity")
        chain = event["chain"]
        if not isinstance(chain, list) or len(chain) > 9 or any(not isinstance(x, str) or x not in AGENTS for x in chain):
            raise AuditError("Invalid delegation chain")
        if event["operation"] not in OPERATIONS or event["decision"] not in {"allowed", "denied", "attempt", "failed", "succeeded"} or event["reason"] not in REASONS | {None}:
            raise AuditError("Invalid workflow vocabulary")
        status = event["backend_status"]
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise AuditError("Invalid backend status")
        if not optional_id(event["payment_id"]):
            raise AuditError("Invalid payment ID")
    elif event.get("source") == "backend":
        keys = {"schema", "source", "source_id", "record_id", "timestamp", "actor", "action", "payment_id", "details"}
        if set(event) != keys:
            raise AuditError("Invalid backend fields")
        uuid_string(event["source_id"]); timestamp(event["timestamp"])
        if not positive(event["record_id"]) or event["actor"] not in ACTORS or event["action"] not in ACTIONS or not optional_id(event["payment_id"]):
            raise AuditError("Invalid backend event")
        details = event["details"]
        if not isinstance(details, dict) or not set(details) <= {"version", "invoice_id", "vendor_id", "po_id", "fields", "stage", "approvals_retained", "simulated"}:
            raise AuditError("Invalid backend details")
        for key in ("version", "invoice_id", "vendor_id", "po_id"):
            if key in details and not positive(details[key]):
                raise AuditError("Invalid backend detail ID")
        if "fields" in details and (not isinstance(details["fields"], list) or len(details["fields"]) > len(FIELDS) or any(not isinstance(x, str) or x not in FIELDS for x in details["fields"])):
            raise AuditError("Invalid changed fields")
        if "stage" in details and details["stage"] not in {"finance", "treasury"}:
            raise AuditError("Invalid approval stage")
        for key in ("approvals_retained", "simulated"):
            if key in details and type(details[key]) is not bool:
                raise AuditError("Invalid backend flag")
    else:
        raise AuditError("Unknown source")
    return event


def workflow_event(trace_event):
    if not isinstance(trace_event, dict) or "schema" in trace_event or "source" in trace_event:
        raise AuditError("Invalid workflow trace")
    event = {"schema": 1, "source": "workflow", **trace_event}
    return validate(event)


def backend_event(row, source_id):
    if set(row) != {"id", "actor", "action", "payment_id", "details", "created_at"}:
        raise AuditError("Unexpected backend record fields")
    try:
        details = json.loads(row["details"]) if isinstance(row["details"], str) else row["details"]
    except (ValueError, TypeError) as exc:
        raise AuditError("Invalid backend details JSON") from exc
    return validate({"schema": 1, "source": "backend", "source_id": source_id,
                     "record_id": row["id"], "timestamp": row["created_at"],
                     "actor": row["actor"], "action": row["action"],
                     "payment_id": row["payment_id"], "details": details})


def digest(seq, previous, event):
    payload = {"event": event, "previous_hash": previous, "sequence": seq}
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def verify_export(document, checkpoint=None):
    """Verify an export against itself and optionally an independently trusted exact head."""
    if not isinstance(document, dict) or set(document) != {"format", "checkpoint", "entries"} or document["format"] != "synthetic-audit-chain-v1" or not isinstance(document["entries"], list):
        raise AuditError("Invalid export structure")
    previous = GENESIS
    seen = set()
    for expected, record in enumerate(document["entries"], 1):
        try:
            if not isinstance(record, dict) or set(record) != {"sequence", "previous_hash", "event", "entry_hash"}:
                raise AuditError("Invalid export entry")
            seq, prev, event, entry_hash = (record[k] for k in ("sequence", "previous_hash", "event", "entry_hash"))
            validate(event)
            if type(seq) is not int or seq != expected or prev != previous or entry_hash != digest(seq, prev, event):
                raise AuditError("Ledger integrity check failed")
            if event["source"] == "backend":
                key = (event["source_id"], event["record_id"])
                if key in seen:
                    raise AuditError("Duplicate backend record")
                seen.add(key)
            previous = entry_hash
        except (ValueError, TypeError, KeyError) as exc:
            raise AuditError("Ledger integrity check failed") from exc
    actual = {"sequence": len(document["entries"]), "hash": previous}
    if document["checkpoint"] != actual:
        raise AuditError("Export checkpoint does not match contents")
    if checkpoint is not None and checkpoint != actual:
        raise AuditError("Ledger does not match the trusted checkpoint")
    return actual


def _verified_rows(conn, checkpoint=None):
    rows = conn.execute("SELECT sequence, previous_hash, event_json, entry_hash FROM entries ORDER BY sequence").fetchall()
    records = []
    for seq, prev, event_json, entry_hash in rows:
        try:
            event = json.loads(event_json)
            if canonical(event) != event_json:
                raise AuditError("Noncanonical event JSON")
        except (ValueError, TypeError) as exc:
            raise AuditError("Ledger integrity check failed") from exc
        records.append({"sequence": seq, "previous_hash": prev, "event": event, "entry_hash": entry_hash})
    head = {"sequence": len(records), "hash": records[-1]["entry_hash"] if records else GENESIS}
    verify_export({"format": "synthetic-audit-chain-v1", "checkpoint": head, "entries": records}, checkpoint)
    return records, head


class Ledger:
    def __init__(self, path, *, create=True):
        self.path = str(path)
        if not create:
            return
        with sqlite3.connect(self.path, timeout=30) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS entries (
                    sequence INTEGER PRIMARY KEY, previous_hash TEXT NOT NULL,
                    event_json TEXT NOT NULL, entry_hash TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
                BEGIN SELECT RAISE(ABORT, 'append only'); END;
                CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
                BEGIN SELECT RAISE(ABORT, 'append only'); END;
            """)

    def append(self, event):
        return self.append_many([event])[0]

    def append_many(self, events, *, skip_existing_backend=False):
        # Materialize and validate before acquiring a write lock; no raw values enter errors.
        events = [json.loads(canonical(validate(event))) for event in events]
        uri = Path(self.path).resolve().as_uri() + "?mode=rw"
        conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            records, head = _verified_rows(conn)
            existing = {(r["event"]["source_id"], r["event"]["record_id"]): r["event"]
                        for r in records if r["event"]["source"] == "backend"}
            inserted = []
            for event in events:
                if event["source"] == "backend":
                    key = (event["source_id"], event["record_id"])
                    if key in existing:
                        if skip_existing_backend and existing[key] == event:
                            continue
                        raise AuditError("Backend record already exists or changed")
                    existing[key] = event
                seq = head["sequence"] + 1
                entry_hash = digest(seq, head["hash"], event)
                conn.execute("INSERT INTO entries VALUES (?, ?, ?, ?)", (seq, head["hash"], canonical(event), entry_hash))
                inserted.append({"sequence": seq, "previous_hash": head["hash"], "event": event, "entry_hash": entry_hash})
                head = {"sequence": seq, "hash": entry_hash}
            conn.commit()
            return inserted
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def export(self, checkpoint=None):
        uri = Path(self.path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
        try:
            conn.execute("BEGIN")
            records, head = _verified_rows(conn, checkpoint)
            conn.commit()
            return {"format": "synthetic-audit-chain-v1", "checkpoint": head, "entries": records}
        finally:
            conn.close()


def import_backend(ledger, source_path, source_id):
    """Read one consistent local SQLite snapshot without modifying the source."""
    uuid_string(source_id)
    if Path(source_path).resolve() == Path(ledger.path).resolve():
        raise AuditError("Source and ledger must be distinct files")
    uri = Path(source_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")
        rows = conn.execute("SELECT id, actor, action, payment_id, details, created_at FROM audit ORDER BY id").fetchall()
        events = [backend_event(dict(row), source_id) for row in rows]
        conn.commit()
    finally:
        conn.close()
    return ledger.append_many(events, skip_existing_backend=True)


def main():
    parser = argparse.ArgumentParser(description="Synthetic local audit ledger")
    parser.add_argument("ledger", help="ledger SQLite file")
    subs = parser.add_subparsers(dest="command", required=True)
    ingest = subs.add_parser("import-backend", help="read a synthetic backend database snapshot")
    ingest.add_argument("database"); ingest.add_argument("source_id", help="canonical UUID for this database generation")
    verify = subs.add_parser("verify", help="verify and print the current checkpoint")
    verify.add_argument("--checkpoint", help="JSON file containing a previously trusted exact checkpoint")
    subs.add_parser("export", help="verify and export JSON to stdout")
    args = parser.parse_args()
    ledger = Ledger(args.ledger, create=args.command == "import-backend")
    if args.command == "import-backend":
        added = import_backend(ledger, args.database, args.source_id)
        print(canonical({"imported": len(added), "checkpoint": ledger.export()["checkpoint"]}))
    elif args.command == "verify":
        checkpoint = json.loads(Path(args.checkpoint).read_text(encoding="utf-8")) if args.checkpoint else None
        print(canonical(ledger.export(checkpoint)["checkpoint"]))
    else:
        print(canonical(ledger.export()))


if __name__ == "__main__":
    main()
