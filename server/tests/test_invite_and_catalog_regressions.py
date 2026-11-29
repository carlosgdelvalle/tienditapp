"""Concurrency and referential-integrity regressions for employee/catalog flows."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from server.tests.test_purchasing import _supplier

pytestmark = pytest.mark.usefixtures("staff")
OWNER = {"X-Employee-Id": "1"}


def test_employee_invite_has_only_one_successful_concurrent_acceptance(app, client, db):
    created = client.post(
        "/api/employees/invites",
        headers=OWNER,
        json={"name": "Empleado concurrente"},
    )
    assert created.status_code == 200, created.text
    token = created.json()["token"]
    employee_id = created.json()["employeeId"]
    clients = [TestClient(app), TestClient(app)]
    barrier = threading.Barrier(2)

    def accept(index: int):
        barrier.wait(timeout=10)
        return clients[index].post(
            f"/api/employees/invites/{token}/accept",
            json={"nickname": f"Dispositivo {index}"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(accept, range(2)))

    assert sorted(response.status_code for response in responses) == [200, 410]
    winner = next(index for index, response in enumerate(responses) if response.status_code == 200)
    employee = db.execute(
        "SELECT active, nickname FROM employees WHERE id = ?", (employee_id,)
    ).fetchone()
    assert tuple(employee) == (1, f"Dispositivo {winner}")
    invite = db.execute(
        "SELECT accepted FROM invites WHERE token = ?", (token,)
    ).fetchone()
    assert invite["accepted"] == 1
    assert client.post(
        f"/api/employees/invites/{token}/accept", json={"nickname": "Otro"}
    ).status_code == 410


def test_catalog_delete_with_draft_purchase_order_returns_409(client, db):
    supplier = _supplier(client)
    purchase_order = client.post(
        "/api/purchase-orders",
        headers=OWNER,
        json={
            "supplierId": supplier["id"],
            "lines": [{"productId": 1, "qtyMilli": 1000, "unitCostCents": 900}],
        },
    )
    assert purchase_order.status_code == 200, purchase_order.text
    assert purchase_order.json()["status"] == "draft"

    response = client.delete("/api/catalog/1", headers=OWNER)
    assert response.status_code == 409, response.text
    assert "órdenes de compra" in response.json()["detail"]
    assert db.execute("SELECT COUNT(*) FROM products WHERE id = 1").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM po_lines WHERE product_id = 1").fetchone()[0] == 1
