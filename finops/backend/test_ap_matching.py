from concurrent.futures import ThreadPoolExecutor
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "ap.db", allow_stale=False, auth_mode="demo")) as active:
        yield active


def headers(user):
    return {"X-User": user}


def create_vendor(client, name="Example Supplier", code="SUP-1", approve=True):
    result = client.post("/api/vendors", headers=headers("alice"), json={"name": name, "vendor_code": code})
    assert result.status_code == 201
    vendor = result.json()
    if approve:
        assert client.post(f"/api/vendors/{vendor['id']}/approve", headers=headers("bob")).status_code == 200
    return vendor


def create_po(client, vendor_id, amount=10000, number="PO-1", approve=True):
    result = client.post("/api/purchase-orders", headers=headers("alice"), json={
        "vendor_id": vendor_id, "po_number": number, "amount_cents": amount, "currency": "USD"})
    assert result.status_code == 201
    order = result.json()
    if approve:
        assert client.post(f"/api/purchase-orders/{order['id']}/submit", headers=headers("alice")).status_code == 200
        assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("bob")).status_code == 200
    return order


def create_invoice(client, vendor_id=None, po_id=None, number="INV-1", amount=6000, currency="USD", vendor="Example Supplier"):
    payload = {"vendor": vendor, "invoice_number": number, "amount_cents": amount, "currency": currency}
    if vendor_id is not None:
        payload.update({"vendor_id": vendor_id, "po_id": po_id})
    return client.post("/api/invoices", headers=headers("alice"), json=payload)


def submit_invoice(client, invoice_id):
    return client.post(f"/api/invoices/{invoice_id}/submit", headers=headers("alice"))


def approve_invoice(client, invoice_id):
    return client.post(f"/api/invoices/{invoice_id}/approve", headers=headers("bob"))


def test_linked_end_to_end_and_cumulative_budget(client):
    vendor = create_vendor(client)
    order = create_po(client, vendor["id"])
    first = create_invoice(client, vendor["id"], order["id"]).json()
    assert submit_invoice(client, first["id"]).status_code == 200
    assert approve_invoice(client, first["id"]).status_code == 200
    second = create_invoice(client, vendor["id"], order["id"], number="INV-2", amount=5000).json()
    assert submit_invoice(client, second["id"]).status_code == 200
    assert approve_invoice(client, second["id"]).status_code == 409
    changed = client.patch(f"/api/invoices/{second['id']}", headers=headers("alice"), json={"amount_cents": 4000}).json()
    assert changed["status"] == "draft" and changed["version"] == 2
    assert submit_invoice(client, second["id"]).status_code == 200
    assert approve_invoice(client, second["id"]).status_code == 200
    audit = client.get("/api/audit", headers=headers("admin")).json()
    assert {"vendor_create", "vendor_approve", "po_create", "po_submit", "po_approve", "invoice_approve"}.issubset({event["action"] for event in audit})


def test_vendor_and_po_transitions(client):
    vendor = create_vendor(client, approve=False)
    assert client.post("/api/vendors", headers=headers("bob"), json={"name": "Other", "vendor_code": "OTHER"}).status_code == 403
    assert client.post("/api/vendors", headers=headers("alice"), json={"name": " example supplier ", "vendor_code": "SUP-2"}).status_code == 409
    assert client.post("/api/vendors", headers=headers("alice"), json={"name": "Other", "vendor_code": "sup-1"}).status_code == 409
    assert client.post("/api/purchase-orders", headers=headers("alice"), json={"vendor_id": vendor["id"], "po_number": "PO-1", "amount_cents": 100, "currency": "USD"}).status_code == 409
    assert client.post(f"/api/vendors/{vendor['id']}/approve", headers=headers("alice")).status_code == 403
    assert client.post(f"/api/vendors/{vendor['id']}/approve", headers=headers("bob")).status_code == 200
    order = create_po(client, vendor["id"], approve=False)
    assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("bob")).status_code == 409
    assert client.post(f"/api/purchase-orders/{order['id']}/submit", headers=headers("bob")).status_code == 403
    assert client.post(f"/api/purchase-orders/{order['id']}/submit", headers=headers("alice")).status_code == 200
    assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("alice")).status_code == 403
    assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("bob")).status_code == 200
    duplicate_po = client.post("/api/purchase-orders", headers=headers("alice"), json={"vendor_id": vendor["id"], "po_number": "po-1", "amount_cents": 100, "currency": "USD"})
    assert duplicate_po.status_code == 409
    assert client.get("/api/vendors", headers=headers("alice")).json()[0]["status"] == "approved"
    assert client.get(f"/api/purchase-orders/{order['id']}", headers=headers("alice")).json()["status"] == "approved"


def test_invoice_matching_rejections(client):
    vendor = create_vendor(client)
    other = create_vendor(client, "Other Supplier", "SUP-2")
    order = create_po(client, vendor["id"], approve=False)
    assert create_invoice(client, other["id"], order["id"], vendor="Other Supplier").status_code == 409
    assert create_invoice(client, vendor["id"], order["id"], vendor="Wrong name").status_code == 409
    assert client.post("/api/invoices", headers=headers("alice"), json={"vendor": "X", "invoice_number": "A", "amount_cents": 1, "currency": "USD", "vendor_id": vendor["id"]}).status_code == 422
    item = create_invoice(client, vendor["id"], order["id"], currency="EUR").json()
    assert submit_invoice(client, item["id"]).status_code == 200
    assert approve_invoice(client, item["id"]).status_code == 409
    assert client.post(f"/api/purchase-orders/{order['id']}/submit", headers=headers("alice")).status_code == 200
    assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("bob")).status_code == 200
    assert approve_invoice(client, item["id"]).status_code == 409
    assert client.patch(f"/api/invoices/{item['id']}", headers=headers("alice"), json={"currency": "USD"}).status_code == 200
    assert submit_invoice(client, item["id"]).status_code == 200
    assert approve_invoice(client, item["id"]).status_code == 200


def test_duplicates_and_unlinked_legacy_flow(client):
    original = create_invoice(client, number="Invoice-1")
    assert original.status_code == 201
    assert create_invoice(client, number=" invoice-1 ", vendor="example supplier").status_code == 409
    other = create_invoice(client, number="Invoice-2").json()
    assert client.patch(f"/api/invoices/{other['id']}", headers=headers("alice"), json={"invoice_number": "INVOICE-1"}).status_code == 409
    assert submit_invoice(client, original.json()["id"]).status_code == 200
    assert approve_invoice(client, original.json()["id"]).status_code == 200


def test_link_change_invalidates_and_detaches(client):
    vendor = create_vendor(client)
    order = create_po(client, vendor["id"])
    item = create_invoice(client, vendor["id"], order["id"]).json()
    submit_invoice(client, item["id"])
    approve_invoice(client, item["id"])
    assert client.patch(f"/api/invoices/{item['id']}", headers=headers("alice"), json={"po_id": None}).status_code == 422
    detached = client.patch(f"/api/invoices/{item['id']}", headers=headers("alice"), json={"vendor_id": None, "po_id": None}).json()
    assert detached["status"] == "draft" and detached["approver"] is None and detached["version"] == 2
    assert submit_invoice(client, item["id"]).status_code == 200
    assert approve_invoice(client, item["id"]).status_code == 200


def test_concurrent_po_approval_cannot_overspend(client):
    vendor = create_vendor(client)
    order = create_po(client, vendor["id"], amount=10000)
    items = [create_invoice(client, vendor["id"], order["id"], number=number, amount=6000).json() for number in ("A", "B")]
    for item in items:
        assert submit_invoice(client, item["id"]).status_code == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda item: approve_invoice(client, item["id"]).status_code, items))
    assert sorted(statuses) == [200, 409]


def test_concurrent_duplicate_create_is_rejected(client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: create_invoice(client).status_code, range(2)))
    assert sorted(statuses) == [201, 409]


def test_vendor_and_po_same_actor_cannot_approve(tmp_path):
    db = tmp_path / "separation.db"
    with TestClient(create_app(db, auth_mode="demo")) as client:
        vendor = create_vendor(client, approve=False)
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE vendors SET creator='bob' WHERE id=?", (vendor["id"],))
        assert client.post(f"/api/vendors/{vendor['id']}/approve", headers=headers("bob")).status_code == 403
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE vendors SET creator='alice' WHERE id=?", (vendor["id"],))
        assert client.post(f"/api/vendors/{vendor['id']}/approve", headers=headers("bob")).status_code == 200
        order = create_po(client, vendor["id"], approve=False)
        assert client.post(f"/api/purchase-orders/{order['id']}/submit", headers=headers("alice")).status_code == 200
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE purchase_orders SET creator='bob' WHERE id=?", (order["id"],))
        assert client.post(f"/api/purchase-orders/{order['id']}/approve", headers=headers("bob")).status_code == 403


def test_existing_invoice_schema_is_migrated(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, vendor TEXT NOT NULL, invoice_number TEXT NOT NULL, amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, memo TEXT NOT NULL, creator TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL, approver TEXT, approved_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("INSERT INTO invoices VALUES (1, 'Legacy', 'A', 100, 'USD', '', 'alice', 'draft', 1, NULL, NULL, 't', 't')")
        conn.execute("INSERT INTO invoices VALUES (2, 'legacy', 'a', 100, 'USD', '', 'alice', 'draft', 1, NULL, NULL, 't', 't')")
    with TestClient(create_app(db, auth_mode="demo")) as client:
        old = client.get("/api/invoices/1", headers=headers("alice")).json()
        assert old["vendor_id"] is None and old["po_id"] is None
        assert submit_invoice(client, 1).status_code == 200
        assert approve_invoice(client, 1).status_code == 409
        assert create_invoice(client, vendor="Legacy", number="A").status_code == 409
    with TestClient(create_app(db, auth_mode="demo")) as client:
        assert len(client.get("/api/invoices", headers=headers("alice")).json()) == 2
