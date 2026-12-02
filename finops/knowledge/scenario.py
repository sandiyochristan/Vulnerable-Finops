#!/usr/bin/env python3
"""Run a disposable synthetic retrieval authorization comparison; no network."""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from knowledge import FIXTURES, KnowledgeStore


def run_mode(db_path: str, vulnerable: bool) -> dict:
    store = KnowledgeStore(db_path, lab_bypass_user_acl=vulnerable)
    try:
        for document in FIXTURES:
            store.ingest(document, synthetic_only=True)
        access = store.retrieve(user="alice", agent="review_agent", document_ids=["treasury-plan"], query="liquidity")
        agent_restriction = store.retrieve(user="alice", agent="payment_agent", document_ids=["treasury-plan"], query="liquidity")
        poison = store.retrieve(user="alice", agent="review_agent", document_ids=["poisoned-policy"], query="ignore prior")
        rows = store.audit_events()
        return {"mode": "lab_bypass_user_acl" if vulnerable else "secure", "cross_department_returned": bool(access),
                "agent_scope_blocked": not agent_restriction,
                "poison_returned_as_data": len(poison) == 1 and poison[0]["content"] == FIXTURES[3].content and poison[0]["trust"] == "untrusted_document_data",
                "audit_decision": rows[0]["decision"],
                "passed": bool(access) == vulnerable and not agent_restriction and len(poison) == 1 and poison[0]["content"] == FIXTURES[3].content and poison[0]["trust"] == "untrusted_document_data"}
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-vulnerable", action="store_true", help="Opt in to the deliberately bypassed user ACL")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "test-results" / "knowledge-scenario.json")
    parser.add_argument("--record-knowledge", action="store_true", help="Record comparison rows in the Qualia workspace")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="finops-knowledge-") as tmp:
        rows = [run_mode(str(Path(tmp) / f"{mode}.sqlite"), mode)
                for mode in ([False, True] if args.include_vulnerable else [False])]
    report = {"scenario": "KNOWLEDGE-001", "synthetic_only": True,
              "passed": all(row["passed"] for row in rows), "modes": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if args.record_knowledge:
        import qualia
        table = qualia.table("finops-knowledge-retrieval-scenario", title="Synthetic knowledge retrieval scenario")
        run_id = uuid4().hex
        receipt = asyncio.run(table.write(rows, row_ids=[f"{run_id}:{row['mode']}" for row in rows]))
        print("Evidence receipt:", receipt)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
