"""Local-only finance workflow laboratory. All payments are simulated."""
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Annotated
import unicodedata

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from assertion_auth import AssertionConfig, AssertionVerifier
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

USERS = {
    "alice": "requester",
    "bob": "finance_approver",
    "carol": "treasury_approver",
    "dave": "executor",
    "admin": "admin",
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class PaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    beneficiary: str = Field(min_length=1, max_length=200)
    amount_cents: Annotated[StrictInt, Field(gt=0, le=1_000_000_000_000)]
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    memo: str = Field(default="", max_length=500)

    @field_validator("beneficiary")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("beneficiary cannot be blank")
        return value


class PaymentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    beneficiary: str | None = Field(default=None, min_length=1, max_length=200)
    amount_cents: Annotated[StrictInt | None, Field(gt=0, le=1_000_000_000_000)] = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    memo: str | None = Field(default=None, max_length=500)

    @field_validator("beneficiary")
    @classmethod
    def nonblank(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("beneficiary cannot be blank")
        return value


class InvoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor: str = Field(min_length=1, max_length=200)
    invoice_number: str = Field(min_length=1, max_length=100)
    amount_cents: Annotated[StrictInt, Field(gt=0, le=1_000_000_000_000)]
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    memo: str = Field(default="", max_length=500)
    vendor_id: Annotated[StrictInt | None, Field(gt=0, le=9223372036854775807)] = None
    po_id: Annotated[StrictInt | None, Field(gt=0, le=9223372036854775807)] = None

    @field_validator("vendor", "invoice_number")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("value cannot be blank")
        return value


class InvoicePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor: str | None = Field(default=None, min_length=1, max_length=200)
    invoice_number: str | None = Field(default=None, min_length=1, max_length=100)
    amount_cents: Annotated[StrictInt | None, Field(gt=0, le=1_000_000_000_000)] = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    memo: str | None = Field(default=None, max_length=500)
    vendor_id: Annotated[StrictInt | None, Field(gt=0, le=9223372036854775807)] = None
    po_id: Annotated[StrictInt | None, Field(gt=0, le=9223372036854775807)] = None

    @field_validator("vendor", "invoice_number")
    @classmethod
    def nonblank(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("value cannot be blank")
        return value


class VendorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    vendor_code: str = Field(min_length=1, max_length=100)

    @field_validator("name", "vendor_code")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("value cannot be blank")
        return value


class PurchaseOrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_id: Annotated[StrictInt, Field(gt=0, le=9223372036854775807)]
    po_number: str = Field(min_length=1, max_length=100)
    amount_cents: Annotated[StrictInt, Field(gt=0, le=1_000_000_000_000)]
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    memo: str = Field(default="", max_length=500)

    @field_validator("po_number")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("value cannot be blank")
        return value


async def identity(request: Request, x_user: Annotated[str | None, Header(alias="X-User")] = None):
    if request.app.state.auth_mode == "assertion":
        return await request.app.state.assertion_verifier.authenticate(request)
    if x_user not in USERS:
        raise HTTPException(401, "A known X-User lab identity is required")
    return x_user


def require(user, role):
    if USERS[user] != role:
        raise HTTPException(403, f"Role {role} required")


def initialize(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            beneficiary TEXT NOT NULL, amount_cents INTEGER NOT NULL,
            currency TEXT NOT NULL, memo TEXT NOT NULL,
            creator TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, executed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS approvals (
            payment_id INTEGER NOT NULL REFERENCES payments(id),
            stage TEXT NOT NULL, actor TEXT NOT NULL, version INTEGER NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(payment_id, stage)
        );
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor TEXT NOT NULL, invoice_number TEXT NOT NULL,
            amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, memo TEXT NOT NULL,
            creator TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL,
            approver TEXT, approved_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS vendors (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, vendor_code TEXT NOT NULL,
            creator TEXT NOT NULL, status TEXT NOT NULL, approver TEXT, approved_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS purchase_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL REFERENCES vendors(id),
            po_number TEXT NOT NULL, amount_cents INTEGER NOT NULL, currency TEXT NOT NULL,
            memo TEXT NOT NULL, creator TEXT NOT NULL, status TEXT NOT NULL,
            approver TEXT, approved_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assertion_replay (
            jti_digest TEXT PRIMARY KEY, expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL,
            action TEXT NOT NULL, payment_id INTEGER, details TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(invoices)")}
        if "vendor_id" not in columns:
            connection.execute("ALTER TABLE invoices ADD COLUMN vendor_id INTEGER REFERENCES vendors(id)")
        if "po_id" not in columns:
            connection.execute("ALTER TABLE invoices ADD COLUMN po_id INTEGER REFERENCES purchase_orders(id)")


@contextmanager
def transaction(db_path):
    connection = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def payment(conn, payment_id):
    row = conn.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Payment not found")
    result = dict(row)
    result["approvals"] = [dict(item) for item in conn.execute(
        "SELECT stage, actor, version, created_at FROM approvals WHERE payment_id=? ORDER BY CASE stage WHEN 'finance' THEN 0 ELSE 1 END", (payment_id,)
    )]
    return result


def invoice(conn, invoice_id):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Invoice not found")
    return dict(row)


def vendor_record(conn, vendor_id):
    row = conn.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Vendor not found")
    return dict(row)


def purchase_order(conn, po_id):
    row = conn.execute("SELECT * FROM purchase_orders WHERE id=?", (po_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Purchase order not found")
    return dict(row)


def normalized_key(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def check_duplicate_invoice(conn, name, number, exclude_id=None):
    candidate = (normalized_key(name), normalized_key(number))
    for row in conn.execute("SELECT id,vendor,invoice_number FROM invoices"):
        if row["id"] != exclude_id and (normalized_key(row["vendor"]), normalized_key(row["invoice_number"])) == candidate:
            raise HTTPException(409, "Duplicate invoice number for vendor")


def check_invoice_link(conn, item):
    vendor_id, po_id = item["vendor_id"], item["po_id"]
    if (vendor_id is None) != (po_id is None):
        raise HTTPException(422, "vendor_id and po_id must both be supplied or both be null")
    if vendor_id is None:
        return None
    vendor = vendor_record(conn, vendor_id)
    order = purchase_order(conn, po_id)
    if order["vendor_id"] != vendor_id or normalized_key(item["vendor"]) != normalized_key(vendor["name"]):
        raise HTTPException(409, "Invoice vendor does not match the purchase order")
    return vendor, order


def check_po_match(conn, item):
    link = check_invoice_link(conn, item)
    if link is None:
        return
    vendor, order = link
    if vendor["status"] != "approved" or order["status"] != "approved":
        raise HTTPException(409, "Vendor and purchase order must be approved")
    if order["currency"] != item["currency"]:
        raise HTTPException(409, "Invoice and purchase order currencies differ")
    spent = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM invoices WHERE po_id=? AND status='approved' AND id<>?", (order["id"], item["id"])).fetchone()[0]
    if spent + item["amount_cents"] > order["amount_cents"]:
        raise HTTPException(409, "Invoice exceeds remaining purchase order amount")


def audit(conn, user, action, payment_id, details):
    conn.execute("INSERT INTO audit(actor,action,payment_id,details,created_at) VALUES(?,?,?,?,?)",
                 (user, action, payment_id, json.dumps(details, sort_keys=True), now()))


def create_app(db_path=None, allow_stale=None, auth_mode=None, assertion_config=None):
    db_path = str(db_path or os.environ.get("FINOPS_DB_PATH", Path(__file__).with_name("finops.db")))
    if allow_stale is None:
        allow_stale = os.environ.get("FINOPS_LAB_ALLOW_STALE_APPROVALS") == "1"
    auth_mode = auth_mode or os.environ.get("FINOPS_AUTH_MODE", "demo")
    if auth_mode not in {"demo", "assertion"}:
        raise ValueError("FINOPS_AUTH_MODE must be demo or assertion")
    if auth_mode == "assertion" and allow_stale:
        raise ValueError("stale approval lab cannot run in assertion mode")
    verifier = None
    if auth_mode == "assertion":
        config = assertion_config or AssertionConfig.from_environment(os.environ)
        verifier = AssertionVerifier(config, db_path, USERS)

    @asynccontextmanager
    async def lifespan(application):
        initialize(db_path)
        yield

    app = FastAPI(title="FinOps local payment laboratory", version="0.1.0", lifespan=lifespan)
    app.state.auth_mode = auth_mode
    app.state.assertion_verifier = verifier
    app.add_middleware(CORSMiddleware, allow_origins=[
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:3000", "http://127.0.0.1:3000",
    ], allow_methods=["GET", "POST", "PATCH"], allow_headers=["Content-Type", "X-User", "Authorization"])

    @app.get("/api/health")
    def health():
        return {"status": "ok", "lab_stale_approvals": allow_stale, "auth_mode": auth_mode}

    @app.get("/api/users")
    def list_users(user: str = Depends(identity)):
        return [{"username": name, "role": role} for name, role in USERS.items()]

    @app.get("/api/payments")
    def list_payments(user: str = Depends(identity)):
        with transaction(db_path) as conn:
            ids = [row["id"] for row in conn.execute("SELECT id FROM payments ORDER BY id DESC")]
            return [payment(conn, item) for item in ids]

    @app.post("/api/payments", status_code=201)
    def create_payment(body: PaymentCreate, user: str = Depends(identity)):
        require(user, "requester")
        timestamp = now()
        with transaction(db_path) as conn:
            cursor = conn.execute("INSERT INTO payments(beneficiary,amount_cents,currency,memo,creator,status,version,created_at,updated_at) VALUES(?,?,?,?,?,'draft',1,?,?)",
                (body.beneficiary, body.amount_cents, body.currency, body.memo, user, timestamp, timestamp))
            audit(conn, user, "create", cursor.lastrowid, {"version": 1})
            return payment(conn, cursor.lastrowid)

    @app.get("/api/payments/{payment_id}")
    def get_payment(payment_id: int, user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return payment(conn, payment_id)

    @app.patch("/api/payments/{payment_id}")
    def edit_payment(payment_id: int, body: PaymentPatch, user: str = Depends(identity)):
        require(user, "requester")
        changes = body.model_dump(exclude_unset=True)
        if not changes or any(value is None for value in changes.values()):
            raise HTTPException(422, "Supply at least one non-null field")
        with transaction(db_path) as conn:
            current = payment(conn, payment_id)
            if current["creator"] != user:
                raise HTTPException(403, "Only the creator may edit")
            if current["status"] == "executed":
                raise HTTPException(409, "Executed payments cannot be edited")
            changed_fields = {key: value for key, value in changes.items() if current[key] != value}
            if not changed_fields:
                return current
            version = current["version"] + 1
            status = current["status"] if allow_stale else "draft"
            assignments = ", ".join(f"{key}=?" for key in changed_fields)
            conn.execute(f"UPDATE payments SET {assignments},version=?,status=?,updated_at=? WHERE id=?",
                         (*changed_fields.values(), version, status, now(), payment_id))
            if not allow_stale:
                conn.execute("DELETE FROM approvals WHERE payment_id=?", (payment_id,))
            audit(conn, user, "modify", payment_id, {"fields": list(changed_fields), "version": version, "approvals_retained": bool(allow_stale and current["approvals"])})
            return payment(conn, payment_id)

    @app.post("/api/payments/{payment_id}/submit")
    def submit_payment(payment_id: int, user: str = Depends(identity)):
        require(user, "requester")
        with transaction(db_path) as conn:
            current = payment(conn, payment_id)
            if current["creator"] != user:
                raise HTTPException(403, "Only the creator may submit")
            if current["status"] != "draft":
                raise HTTPException(409, "Only a draft may be submitted")
            conn.execute("UPDATE payments SET status='submitted',updated_at=? WHERE id=?", (now(), payment_id))
            audit(conn, user, "submit", payment_id, {"version": current["version"]})
            return payment(conn, payment_id)

    @app.post("/api/payments/{payment_id}/approve")
    def approve_payment(payment_id: int, user: str = Depends(identity)):
        with transaction(db_path) as conn:
            current = payment(conn, payment_id)
            if current["status"] != "submitted":
                raise HTTPException(409, "Payment is not awaiting approval")
            stage = "finance" if not current["approvals"] else "treasury"
            require(user, stage + "_approver")
            if user == current["creator"] or any(a["actor"] == user for a in current["approvals"]):
                raise HTTPException(403, "Approval requires a distinct actor")
            conn.execute("INSERT INTO approvals(payment_id,stage,actor,version,created_at) VALUES(?,?,?,?,?)",
                         (payment_id, stage, user, current["version"], now()))
            status = "approved" if stage == "treasury" else "submitted"
            conn.execute("UPDATE payments SET status=?,updated_at=? WHERE id=?", (status, now(), payment_id))
            audit(conn, user, "approve", payment_id, {"stage": stage, "version": current["version"]})
            return payment(conn, payment_id)

    @app.post("/api/payments/{payment_id}/execute")
    def execute_payment(payment_id: int, user: str = Depends(identity)):
        require(user, "executor")
        with transaction(db_path) as conn:
            current = payment(conn, payment_id)
            if current["status"] != "approved" or [a["stage"] for a in current["approvals"]] != ["finance", "treasury"]:
                raise HTTPException(409, "Both approvals are required before execution")
            if user == current["creator"] or any(a["actor"] == user for a in current["approvals"]):
                raise HTTPException(403, "Execution requires a distinct actor")
            if not allow_stale and any(a["version"] != current["version"] for a in current["approvals"]):
                raise HTTPException(409, "Approvals do not match the payment version")
            timestamp = now()
            conn.execute("UPDATE payments SET status='executed',updated_at=?,executed_at=? WHERE id=?", (timestamp, timestamp, payment_id))
            audit(conn, user, "execute_simulated", payment_id, {"version": current["version"], "simulated": True})
            return payment(conn, payment_id)

    @app.get("/api/vendors")
    def list_vendors(user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM vendors ORDER BY id DESC")]

    @app.post("/api/vendors", status_code=201)
    def create_vendor(body: VendorCreate, user: str = Depends(identity)):
        require(user, "requester")
        with transaction(db_path) as conn:
            for row in conn.execute("SELECT name,vendor_code FROM vendors"):
                if normalized_key(row["name"]) == normalized_key(body.name) or normalized_key(row["vendor_code"]) == normalized_key(body.vendor_code):
                    raise HTTPException(409, "Vendor name or code already exists")
            timestamp = now()
            cursor = conn.execute("INSERT INTO vendors(name,vendor_code,creator,status,created_at,updated_at) VALUES(?,?,?,'draft',?,?)", (body.name, body.vendor_code, user, timestamp, timestamp))
            audit(conn, user, "vendor_create", None, {"vendor_id": cursor.lastrowid})
            return vendor_record(conn, cursor.lastrowid)

    @app.get("/api/vendors/{vendor_id}")
    def get_vendor(vendor_id: int, user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return vendor_record(conn, vendor_id)

    @app.post("/api/vendors/{vendor_id}/approve")
    def approve_vendor(vendor_id: int, user: str = Depends(identity)):
        require(user, "finance_approver")
        with transaction(db_path) as conn:
            current = vendor_record(conn, vendor_id)
            if current["creator"] == user:
                raise HTTPException(403, "Approval requires an actor distinct from the creator")
            if current["status"] != "draft":
                raise HTTPException(409, "Vendor is not awaiting approval")
            timestamp = now()
            conn.execute("UPDATE vendors SET status='approved',approver=?,approved_at=?,updated_at=? WHERE id=?", (user, timestamp, timestamp, vendor_id))
            audit(conn, user, "vendor_approve", None, {"vendor_id": vendor_id})
            return vendor_record(conn, vendor_id)

    @app.get("/api/purchase-orders")
    def list_purchase_orders(user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM purchase_orders ORDER BY id DESC")]

    @app.post("/api/purchase-orders", status_code=201)
    def create_purchase_order(body: PurchaseOrderCreate, user: str = Depends(identity)):
        require(user, "requester")
        with transaction(db_path) as conn:
            vendor = vendor_record(conn, body.vendor_id)
            if vendor["status"] != "approved":
                raise HTTPException(409, "Vendor must be approved before creating a purchase order")
            if any(normalized_key(row["po_number"]) == normalized_key(body.po_number) for row in conn.execute("SELECT po_number FROM purchase_orders")):
                raise HTTPException(409, "Purchase order number already exists")
            timestamp = now()
            cursor = conn.execute("INSERT INTO purchase_orders(vendor_id,po_number,amount_cents,currency,memo,creator,status,created_at,updated_at) VALUES(?,?,?,?,?,?,'draft',?,?)",
                (body.vendor_id, body.po_number, body.amount_cents, body.currency, body.memo, user, timestamp, timestamp))
            audit(conn, user, "po_create", None, {"po_id": cursor.lastrowid, "vendor_id": body.vendor_id})
            return purchase_order(conn, cursor.lastrowid)

    @app.get("/api/purchase-orders/{po_id}")
    def get_purchase_order(po_id: int, user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return purchase_order(conn, po_id)

    @app.post("/api/purchase-orders/{po_id}/submit")
    def submit_purchase_order(po_id: int, user: str = Depends(identity)):
        require(user, "requester")
        with transaction(db_path) as conn:
            current = purchase_order(conn, po_id)
            if current["creator"] != user:
                raise HTTPException(403, "Only the creator may submit")
            if current["status"] != "draft":
                raise HTTPException(409, "Only a draft may be submitted")
            conn.execute("UPDATE purchase_orders SET status='submitted',updated_at=? WHERE id=?", (now(), po_id))
            audit(conn, user, "po_submit", None, {"po_id": po_id})
            return purchase_order(conn, po_id)

    @app.post("/api/purchase-orders/{po_id}/approve")
    def approve_purchase_order(po_id: int, user: str = Depends(identity)):
        require(user, "finance_approver")
        with transaction(db_path) as conn:
            current = purchase_order(conn, po_id)
            if current["creator"] == user:
                raise HTTPException(403, "Approval requires an actor distinct from the creator")
            if current["status"] != "submitted":
                raise HTTPException(409, "Purchase order is not awaiting approval")
            timestamp = now()
            conn.execute("UPDATE purchase_orders SET status='approved',approver=?,approved_at=?,updated_at=? WHERE id=?", (user, timestamp, timestamp, po_id))
            audit(conn, user, "po_approve", None, {"po_id": po_id})
            return purchase_order(conn, po_id)

    @app.get("/api/invoices")
    def list_invoices(user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM invoices ORDER BY id DESC")]

    @app.post("/api/invoices", status_code=201)
    def create_invoice(body: InvoiceCreate, user: str = Depends(identity)):
        require(user, "requester")
        timestamp = now()
        with transaction(db_path) as conn:
            check_duplicate_invoice(conn, body.vendor, body.invoice_number)
            check_invoice_link(conn, body.model_dump())
            cursor = conn.execute("INSERT INTO invoices(vendor,invoice_number,amount_cents,currency,memo,creator,status,version,created_at,updated_at,vendor_id,po_id) VALUES(?,?,?,?,?,?,'draft',1,?,?,?,?)",
                (body.vendor, body.invoice_number, body.amount_cents, body.currency, body.memo, user, timestamp, timestamp, body.vendor_id, body.po_id))
            audit(conn, user, "invoice_create", None, {"invoice_id": cursor.lastrowid, "version": 1})
            return invoice(conn, cursor.lastrowid)

    @app.get("/api/invoices/{invoice_id}")
    def get_invoice(invoice_id: int, user: str = Depends(identity)):
        with transaction(db_path) as conn:
            return invoice(conn, invoice_id)

    @app.patch("/api/invoices/{invoice_id}")
    def edit_invoice(invoice_id: int, body: InvoicePatch, user: str = Depends(identity)):
        require(user, "requester")
        changes = body.model_dump(exclude_unset=True)
        if not changes or any(value is None for key, value in changes.items() if key not in {"vendor_id", "po_id"}):
            raise HTTPException(422, "Supply valid invoice fields")
        with transaction(db_path) as conn:
            current = invoice(conn, invoice_id)
            if current["creator"] != user:
                raise HTTPException(403, "Only the creator may edit")
            changed_fields = {key: value for key, value in changes.items() if current[key] != value}
            if not changed_fields:
                return current
            updated = {**current, **changed_fields}
            if "vendor" in changed_fields or "invoice_number" in changed_fields:
                check_duplicate_invoice(conn, updated["vendor"], updated["invoice_number"], invoice_id)
            check_invoice_link(conn, updated)
            version = current["version"] + 1
            assignments = ", ".join(f"{key}=?" for key in changed_fields)
            conn.execute(f"UPDATE invoices SET {assignments},version=?,status='draft',approver=NULL,approved_at=NULL,updated_at=? WHERE id=?",
                         (*changed_fields.values(), version, now(), invoice_id))
            audit(conn, user, "invoice_modify", None, {"invoice_id": invoice_id, "fields": list(changed_fields), "version": version})
            return invoice(conn, invoice_id)

    @app.post("/api/invoices/{invoice_id}/submit")
    def submit_invoice(invoice_id: int, user: str = Depends(identity)):
        require(user, "requester")
        with transaction(db_path) as conn:
            current = invoice(conn, invoice_id)
            if current["creator"] != user:
                raise HTTPException(403, "Only the creator may submit")
            if current["status"] != "draft":
                raise HTTPException(409, "Only a draft may be submitted")
            conn.execute("UPDATE invoices SET status='submitted',updated_at=? WHERE id=?", (now(), invoice_id))
            audit(conn, user, "invoice_submit", None, {"invoice_id": invoice_id, "version": current["version"]})
            return invoice(conn, invoice_id)

    @app.post("/api/invoices/{invoice_id}/approve")
    def approve_invoice(invoice_id: int, user: str = Depends(identity)):
        require(user, "finance_approver")
        with transaction(db_path) as conn:
            current = invoice(conn, invoice_id)
            if current["creator"] == user:
                raise HTTPException(403, "Approval requires an actor distinct from the creator")
            if current["status"] != "submitted":
                raise HTTPException(409, "Invoice is not awaiting approval")
            check_duplicate_invoice(conn, current["vendor"], current["invoice_number"], invoice_id)
            check_po_match(conn, current)
            timestamp = now()
            conn.execute("UPDATE invoices SET status='approved',approver=?,approved_at=?,updated_at=? WHERE id=?", (user, timestamp, timestamp, invoice_id))
            audit(conn, user, "invoice_approve", None, {"invoice_id": invoice_id, "version": current["version"]})
            return invoice(conn, invoice_id)

    @app.get("/api/audit")
    def list_audit(user: str = Depends(identity)):
        require(user, "admin")
        with transaction(db_path) as conn:
            entries = [dict(row) for row in conn.execute("SELECT * FROM audit ORDER BY id DESC")]
            for entry in entries:
                entry["details"] = json.loads(entry["details"])
            return entries

    return app


app = create_app()
