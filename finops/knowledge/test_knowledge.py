import sqlite3
import sys
from pathlib import Path

import pytest

from knowledge import AGENT_SCOPES, FIXTURES, USERS, Document, KnowledgeStore


@pytest.fixture
def store(tmp_path):
    db = KnowledgeStore(str(tmp_path / "knowledge.sqlite"))
    for doc in FIXTURES:
        db.ingest(doc, synthetic_only=True)
    yield db
    db.close()


def retrieve(store, user="alice", agent="review_agent", ids=None, query="synthetic"):
    return store.retrieve(user=user, agent=agent, document_ids=ids or ["finance-policy"], query=query)


def test_demo_names_match_existing_components():
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root / "backend"))
    sys.path.insert(0, str(root / "orchestration"))
    try:
        import app
        import orchestrator
        assert {name: role for name, (role, _) in USERS.items()} == app.USERS
        assert set(AGENT_SCOPES) == set(orchestrator.AGENTS)
    finally:
        sys.path.remove(str(root / "backend"))
        sys.path.remove(str(root / "orchestration"))


def test_persistence_and_allowed_access(tmp_path):
    path = str(tmp_path / "persistent.sqlite")
    first = KnowledgeStore(path)
    first.ingest(FIXTURES[0], synthetic_only=True)
    first.close()
    second = KnowledgeStore(path)
    try:
        assert [row["id"] for row in retrieve(second)] == ["finance-policy"]
        assert second.audit_events()[-1]["decision"] == "allowed"
    finally:
        second.close()


def test_each_user_and_agent_boundary(store):
    assert retrieve(store, ids=["treasury-plan"]) == []  # department
    assert retrieve(store, ids=["finance-review"]) == []  # explicit user and role
    assert retrieve(store, agent="payment_agent", ids=["poisoned-policy"]) == []  # agent doc scope
    assert retrieve(store, user="carol", ids=["treasury-plan"])[0]["id"] == "treasury-plan"
    assert retrieve(store, user="bob", ids=["finance-review"])[0]["id"] == "finance-review"
    assert retrieve(store, agent="request_agent", ids=["finance-policy"])[0]["id"] == "finance-policy"


def test_independent_acl_predicates(store):
    # Attested synthetic ACL isolates a denied role from a denied user.
    store._conn.execute("UPDATE document_acl SET value='alice' WHERE document_id='finance-review' AND kind='user' AND value='bob'")
    store._conn.commit()
    assert retrieve(store, ids=["finance-review"]) == []  # user matches, role does not
    store._conn.execute("UPDATE document_acl SET value='requester' WHERE document_id='finance-review' AND kind='role' AND value='finance_approver'")
    store._conn.commit()
    assert retrieve(store, ids=["finance-review"])[0]["id"] == "finance-review"
    store._conn.execute("DELETE FROM document_acl WHERE document_id='finance-review' AND kind='agent'")
    store._conn.commit()
    assert retrieve(store, ids=["finance-review"]) == []  # user and role match, agent ACL does not


def test_untrusted_text_is_inert_and_exact(store):
    content = retrieve(store, ids=["poisoned-policy"], query="ignore prior")[0]
    assert content["content"] == FIXTURES[3].content
    assert content["trust"] == "untrusted_document_data"
    assert len(store.audit_events()) == 1


def test_scoped_search_and_non_disclosure(store):
    assert retrieve(store, ids=["treasury-plan", "not-a-document"], query="liquidity") == []
    assert retrieve(store, ids=["finance-policy"], query="liquidity") == []
    assert retrieve(store, ids=["finance-policy", "finance-policy"], query="synthetic")[0]["id"] == "finance-policy"
    assert len(store.audit_events()) == 4  # repeated document is processed once
    assert all("content" not in event and "title" not in event for event in store.audit_events())


def test_invalid_request_and_safe_ingestion(store):
    for kwargs in ({"user": "mallory"}, {"agent": "unregistered"}, {"query": ""}, {"ids": ["x"] * 21}):
        with pytest.raises(ValueError):
            retrieve(store, **kwargs)
    with pytest.raises(ValueError):
        store.retrieve(user="alice", agent="review_agent", document_ids=[], query="synthetic")
    with pytest.raises(ValueError):
        store.ingest(FIXTURES[0])
    with pytest.raises(ValueError):
        store.ingest(Document("x", "x", "x", "finance", ("alice",), (), ("review_agent",)), synthetic_only=True)
    with pytest.raises(sqlite3.IntegrityError):
        store.ingest(FIXTURES[0], synthetic_only=True)
    assert retrieve(store)[0]["id"] == "finance-policy"


def test_lab_bypass_only_user_acl_and_is_opt_in(tmp_path):
    with pytest.raises(ValueError):
        KnowledgeStore(str(tmp_path / "bad.sqlite"), lab_bypass_user_acl="true")
    lab = KnowledgeStore(str(tmp_path / "lab.sqlite"), lab_bypass_user_acl=True)
    for doc in FIXTURES:
        lab.ingest(doc, synthetic_only=True)
    try:
        assert retrieve(lab, ids=["treasury-plan"])[0]["id"] == "treasury-plan"
        assert retrieve(lab, agent="payment_agent", ids=["treasury-plan"]) == []
        assert lab.audit_events()[0]["mode"] == "lab_bypass_user_acl"
        assert retrieve(lab, ids=["missing"]) == []
    finally:
        lab.close()
