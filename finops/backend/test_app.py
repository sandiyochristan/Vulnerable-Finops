from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
import pytest

from app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.db", allow_stale=False)) as active:
        yield active


def headers(user):
    return {"X-User": user}


def create(client):
    response = client.post("/api/payments", headers=headers("alice"), json={
        "beneficiary": "Example supplier", "amount_cents": 10025,
        "currency": "USD", "memo": "Invoice 1",
    })
    assert response.status_code == 201
    return response.json()


def action(client, payment_id, name, user):
    return client.post(f"/api/payments/{payment_id}/{name}", headers=headers(user))


def approve_all(client, payment_id):
    assert action(client, payment_id, "submit", "alice").status_code == 200
    assert action(client, payment_id, "approve", "bob").status_code == 200
    assert action(client, payment_id, "approve", "carol").status_code == 200


def test_happy_path_and_audit(client):
    original = create(client)
    pid = original["id"]
    assert original["status"] == "draft" and original["version"] == 1
    assert action(client, pid, "execute", "dave").status_code == 409
    approve_all(client, pid)
    completed = action(client, pid, "execute", "dave")
    assert completed.status_code == 200
    assert completed.json()["status"] == "executed"
    assert completed.json()["executed_at"] is not None
    assert action(client, pid, "execute", "dave").status_code == 409
    assert client.patch(f"/api/payments/{pid}", headers=headers("alice"), json={"amount_cents": 1}).status_code == 409
    assert [item["action"] for item in client.get("/api/audit", headers=headers("admin")).json()] == [
        "execute_simulated", "approve", "approve", "submit", "create"]
    assert client.get("/api/payments", headers=headers("alice")).json()[0]["id"] == pid


def test_authorization_and_stage_order(client):
    assert client.get("/api/payments").status_code == 401
    assert client.get("/api/payments", headers=headers("unknown")).status_code == 401
    assert client.get("/api/audit", headers=headers("alice")).status_code == 403
    assert client.post("/api/payments", headers=headers("bob"), json={"beneficiary": "A", "amount_cents": 1, "currency": "USD"}).status_code == 403
    pid = create(client)["id"]
    assert action(client, pid, "submit", "alice").status_code == 200
    assert action(client, pid, "approve", "carol").status_code == 403
    assert action(client, pid, "approve", "alice").status_code == 403
    assert action(client, pid, "approve", "bob").status_code == 200
    assert action(client, pid, "approve", "bob").status_code == 403
    assert action(client, pid, "approve", "carol").status_code == 200
    assert action(client, pid, "execute", "bob").status_code == 403


def test_edit_invalidates_approvals_and_requires_resubmission(client):
    pid = create(client)["id"]
    approve_all(client, pid)
    changed = client.patch(f"/api/payments/{pid}", headers=headers("alice"), json={"amount_cents": 20200}).json()
    assert changed["status"] == "draft" and changed["approvals"] == [] and changed["version"] == 2
    assert action(client, pid, "execute", "dave").status_code == 409
    approve_all(client, pid)
    assert action(client, pid, "execute", "dave").json()["status"] == "executed"


def test_opt_in_stale_approval_lab(tmp_path):
    with TestClient(create_app(tmp_path / "lab.db", allow_stale=True)) as lab:
        pid = create(lab)["id"]
        approve_all(lab, pid)
        changed = lab.patch(f"/api/payments/{pid}", headers=headers("alice"), json={"amount_cents": 999999}).json()
        assert changed["status"] == "approved" and changed["version"] == 2
        assert [item["version"] for item in changed["approvals"]] == [1, 1]
        assert action(lab, pid, "execute", "dave").json()["status"] == "executed"
        events = lab.get("/api/audit", headers=headers("admin")).json()
        assert next(e for e in events if e["action"] == "modify")["details"]["approvals_retained"] is True


def test_validation_and_noop(client):
    base = {"beneficiary": "A", "amount_cents": 1, "currency": "USD"}
    for patch in [{"amount_cents": -1}, {"amount_cents": 1.2}, {"amount_cents": True},
                  {"currency": "usd"}, {"beneficiary": "   "}, {"status": "approved"}]:
        assert client.post("/api/payments", headers=headers("alice"), json={**base, **patch}).status_code == 422
    record = create(client)
    pid = record["id"]
    assert client.patch(f"/api/payments/{pid}", headers=headers("alice"), json={}).status_code == 422
    assert client.patch(f"/api/payments/{pid}", headers=headers("alice"), json={"memo": None}).status_code == 422
    result = client.patch(f"/api/payments/{pid}", headers=headers("alice"), json={"memo": record["memo"]}).json()
    assert result["version"] == 1


def test_concurrent_execution_is_atomic(client):
    pid = create(client)["id"]
    approve_all(client, pid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: action(client, pid, "execute", "dave").status_code, range(2)))
    assert sorted(results) == [200, 409]
    events = client.get("/api/audit", headers=headers("admin")).json()
    assert sum(e["action"] == "execute_simulated" for e in events) == 1
