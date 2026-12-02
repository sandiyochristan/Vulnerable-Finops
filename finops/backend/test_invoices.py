import sqlite3

from fastapi.testclient import TestClient
import pytest

from app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "invoices.db", allow_stale=False)) as active:
        yield active


def headers(user):
    return {"X-User": user}


def body():
    return {"vendor": "Example supplier", "invoice_number": "INV-101", "amount_cents": 17550, "currency": "USD", "memo": "April invoice"}


def create(client):
    response = client.post("/api/invoices", headers=headers("alice"), json=body())
    assert response.status_code == 201
    return response.json()


def action(client, invoice_id, name, user):
    return client.post(f"/api/invoices/{invoice_id}/{name}", headers=headers(user))


def test_create_submit_approve_and_audit(client):
    item = create(client)
    assert item["status"] == "draft" and item["version"] == 1 and item["approver"] is None
    invoice_id = item["id"]
    assert client.get(f"/api/invoices/{invoice_id}", headers=headers("alice")).json() == item
    assert client.get("/api/invoices", headers=headers("bob")).json() == [item]
    assert action(client, invoice_id, "approve", "bob").status_code == 409
    assert action(client, invoice_id, "submit", "alice").json()["status"] == "submitted"
    approved = action(client, invoice_id, "approve", "bob")
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved" and approved.json()["approver"] == "bob"
    assert approved.json()["approved_at"] is not None
    assert action(client, invoice_id, "approve", "bob").status_code == 409
    audit = client.get("/api/audit", headers=headers("admin")).json()
    assert [row["action"] for row in audit] == ["invoice_approve", "invoice_submit", "invoice_create"]
    assert all(row["payment_id"] is None and row["details"]["invoice_id"] == invoice_id for row in audit)


def test_modify_invalidates_and_resubmits(client):
    item = create(client)
    invoice_id = item["id"]
    action(client, invoice_id, "submit", "alice")
    action(client, invoice_id, "approve", "bob")
    same = client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={"memo": item["memo"]}).json()
    assert same["status"] == "approved" and same["version"] == 1
    modified = client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={"amount_cents": 99}).json()
    assert modified["status"] == "draft" and modified["version"] == 2
    assert modified["approver"] is None and modified["approved_at"] is None
    assert action(client, invoice_id, "approve", "bob").status_code == 409
    assert action(client, invoice_id, "submit", "alice").status_code == 200
    assert action(client, invoice_id, "approve", "bob").json()["status"] == "approved"


def test_rbac_and_strict_validation(client):
    assert client.get("/api/invoices").status_code == 401
    assert client.post("/api/invoices", headers=headers("bob"), json=body()).status_code == 403
    for changes in [{"vendor": "  "}, {"invoice_number": ""}, {"amount_cents": True},
                    {"amount_cents": 0}, {"amount_cents": 1.4}, {"currency": "usd"},
                    {"status": "approved"}, {"creator": "bob"}]:
        assert client.post("/api/invoices", headers=headers("alice"), json={**body(), **changes}).status_code == 422
    invoice_id = create(client)["id"]
    assert client.get("/api/invoices/99999", headers=headers("alice")).status_code == 404
    assert client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={}).status_code == 422
    assert client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={"memo": None}).status_code == 422
    assert client.patch(f"/api/invoices/{invoice_id}", headers=headers("bob"), json={"memo": "x"}).status_code == 403
    assert action(client, invoice_id, "submit", "bob").status_code == 403
    assert action(client, invoice_id, "submit", "alice").status_code == 200
    assert action(client, invoice_id, "approve", "alice").status_code == 403
    assert action(client, invoice_id, "approve", "carol").status_code == 403


def test_creator_cannot_approve_even_with_approver_role(tmp_path):
    path = tmp_path / "separation.db"
    with TestClient(create_app(path)) as client:
        invoice_id = create(client)["id"]
        action(client, invoice_id, "submit", "alice")
        # Exercise separation independently of today's mutually exclusive role assignments.
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE invoices SET creator='bob' WHERE id=?", (invoice_id,))
        assert action(client, invoice_id, "approve", "bob").status_code == 403


def test_invoice_invalidation_is_independent_of_payment_lab_toggle(tmp_path):
    with TestClient(create_app(tmp_path / "lab.db", allow_stale=True)) as client:
        invoice_id = create(client)["id"]
        action(client, invoice_id, "submit", "alice")
        action(client, invoice_id, "approve", "bob")
        changed = client.patch(f"/api/invoices/{invoice_id}", headers=headers("alice"), json={"vendor": "Changed supplier"}).json()
        assert changed["status"] == "draft" and changed["approver"] is None
        assert changed["version"] == 2


def test_existing_database_gains_invoice_table_and_persists(tmp_path):
    path = tmp_path / "existing.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE unrelated_legacy_data (value TEXT)")
        conn.execute("INSERT INTO unrelated_legacy_data VALUES ('preserved')")
    with TestClient(create_app(path)) as client:
        invoice_id = create(client)["id"]
    with TestClient(create_app(path)) as client:
        item = client.get(f"/api/invoices/{invoice_id}", headers=headers("alice"))
        assert item.status_code == 200 and item.json()["invoice_number"] == "INV-101"
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM unrelated_legacy_data").fetchone()[0] == "preserved"
