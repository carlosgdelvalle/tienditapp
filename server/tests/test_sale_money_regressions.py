"""Regression coverage for legacy sale idempotency and money invariants.

Every provider in this file is an in-memory SIMULADO double or a probe that
fails if called. No test performs network I/O or creates a real charge.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from server.tests.conftest import create_customer, create_test_employee

pytestmark = pytest.mark.usefixtures("staff")


def sale_payload(payment_method: str, *, customer_id: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "employeeId": 2,
        "items": [{"productId": 1, "qtyMilli": 1000}],
        "paymentMethod": payment_method,
    }
    if payment_method == "cash":
        payload["cashReceivedCents"] = 5000
    if customer_id is not None:
        payload["customerId"] = customer_id
    return payload


def post_sale(client, payload: dict[str, Any], key: str, **headers: str):
    return client.post(
        "/api/sales",
        json=payload,
        headers={"Idempotency-Key": key, **headers},
    )


def test_cash_lost_response_retry_has_one_sale_payment_and_stock_effect(client, db):
    key = "cash-lost-response!!!"
    payload = sale_payload("cash")

    first = post_sale(client, payload, key)
    retry = post_sale(client, payload, key)
    assert first.status_code == retry.status_code == 200
    assert first.json()["id"] == retry.json()["id"]
    sale_id = first.json()["id"]

    changed = {**payload, "items": [{"productId": 1, "qtyMilli": 2000}]}
    conflict = post_sale(client, changed, key)
    assert conflict.status_code == 409

    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
    assert db.execute(
        "SELECT COUNT(*) FROM payments WHERE sale_id = ?", (sale_id,)
    ).fetchone()[0] == 1
    assert db.execute(
        "SELECT COUNT(*) FROM inventory_movements WHERE sale_id = ?", (sale_id,)
    ).fetchone()[0] == 1
    assert db.execute("SELECT stock_milli FROM products WHERE id = 1").fetchone()[0] == 23000


def test_pey_lost_response_retry_reuses_qr_and_never_creates_another(client, fake_pey, db):
    key = "pey-lost-response!!!"
    payload = sale_payload("pey")

    first = post_sale(client, payload, key)
    retry = post_sale(client, payload, key)
    assert first.status_code == retry.status_code == 200
    assert first.json()["id"] == retry.json()["id"]
    assert first.json()["qrId"] == retry.json()["qrId"]
    assert len(fake_pey.qrs) == 1

    changed = {**payload, "items": [{"productId": 1, "qtyMilli": 2000}]}
    assert post_sale(client, changed, key).status_code == 409
    assert len(fake_pey.qrs) == 1
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM inventory_movements").fetchone()[0] == 0


def test_pey_timeout_uncertainty_retry_does_not_call_create_qr(
    client, fake_pey, db, monkeypatch
):
    fake_pey.create_timeout = True
    calls = 0
    original = fake_pey.create_qr

    def counted_create_qr(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(fake_pey, "create_qr", counted_create_qr)
    key = "pey-timeout-lost-response"
    payload = sale_payload("pey")

    first = post_sale(client, payload, key)
    assert first.status_code == 202
    assert first.json()["status"] == "por_conciliar"
    retry = post_sale(client, payload, key)
    assert retry.status_code == 200
    assert retry.json()["status"] == "por_conciliar"
    assert retry.json()["id"] == first.json()["saleId"]
    assert calls == 1
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1


def test_fiado_lost_response_retry_has_one_debt_and_customer_is_fingerprinted(
    client, db
):
    customer = create_customer(client, "Cliente Reintento")
    other = create_customer(client, "Otro Cliente")
    key = "fiado-lost-response!!!"
    payload = sale_payload("fiado", customer_id=customer["id"])

    first = post_sale(client, payload, key)
    retry = post_sale(client, payload, key)
    assert first.status_code == retry.status_code == 200
    assert first.json()["id"] == retry.json()["id"]
    sale_id = first.json()["id"]

    conflict = post_sale(
        client, sale_payload("fiado", customer_id=other["id"]), key
    )
    assert conflict.status_code == 409
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
    charges = db.execute(
        "SELECT customer_id, amount_cents FROM fiado_entries WHERE sale_id = ?",
        (sale_id,),
    ).fetchall()
    assert [(row["customer_id"], row["amount_cents"]) for row in charges] == [
        (customer["id"], 1800)
    ]
    assert db.execute("SELECT stock_milli FROM products WHERE id = 1").fetchone()[0] == 23000


@pytest.mark.parametrize("payment_method", ["cash", "pey", "fiado"])
def test_concurrent_identical_requests_apply_once(client, fake_pey, db, payment_method):
    customer = create_customer(client, "Cliente Concurrente") if payment_method == "fiado" else None
    payload = sale_payload(
        payment_method, customer_id=customer["id"] if customer is not None else None
    )
    key = f"concurrent-{payment_method}-operation"
    workers = 6
    barrier = threading.Barrier(workers)

    def fire(_: int):
        barrier.wait(timeout=10)
        return post_sale(client, payload, key)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        responses = list(pool.map(fire, range(workers)))

    assert [response.status_code for response in responses] == [200] * workers
    assert len({response.json()["id"] for response in responses}) == 1
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM inventory_movements").fetchone()[0] == (
        0 if payment_method == "pey" else 1
    )
    if payment_method == "cash":
        assert db.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 1
    elif payment_method == "fiado":
        assert db.execute(
            "SELECT COUNT(*) FROM fiado_entries WHERE kind = 'charge'"
        ).fetchone()[0] == 1
    else:
        assert len(fake_pey.qrs) == 1


class RealProviderProbe:
    """Unmarked (therefore real/non-simulated) provider boundary for tests."""

    def __init__(self) -> None:
        self.calls = 0

    def create_qr(self, **kwargs):
        self.calls += 1
        raise AssertionError("A real provider must not be called in this test")


def active_account_service(account):
    return SimpleNamespace(resolve_active_bank_account=lambda _tenant_id: account)


def test_simulated_account_is_rejected_before_real_provider_call(app, client, db):
    provider = RealProviderProbe()
    app.state.pey = provider
    app.state.onboarding_service = active_account_service(
        SimpleNamespace(id="ba_sim_local", pey_account_id="pey_sim_account", simulated=True)
    )

    response = post_sale(
        client,
        sale_payload("pey"),
        "real-provider-simulated-account",
        **{"X-Tenant-Id": "tenant-simulado"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "NO_ACTIVE_BANK_ACCOUNT"
    assert provider.calls == 0
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 0


def test_missing_pey_account_id_is_rejected_before_real_provider_call(app, client, db):
    provider = RealProviderProbe()
    app.state.pey = provider
    app.state.onboarding_service = active_account_service(
        SimpleNamespace(id="ba_local_only", pey_account_id=None, simulated=False)
    )

    response = post_sale(
        client,
        sale_payload("pey"),
        "real-provider-missing-account-id",
        **{"X-Tenant-Id": "tenant-real"},
    )
    assert response.status_code == 409
    assert provider.calls == 0
    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 0


def test_real_active_account_uses_pey_id_not_local_id(app, client, fake_pey):
    app.state.onboarding_service = active_account_service(
        SimpleNamespace(
            id="ba_local_must_not_cross",
            pey_account_id="pey_account_active",
            simulated=False,
        )
    )
    response = post_sale(
        client,
        sale_payload("pey"),
        "provider-account-routing",
        **{"X-Tenant-Id": "tenant-real"},
    )
    assert response.status_code == 200, response.text
    qr = fake_pey.qrs[response.json()["qrId"]]
    assert qr["bankAccountId"] == "pey_account_active"
    assert qr["bankAccountId"] != "ba_local_must_not_cross"


def test_explicitly_simulated_pair_keeps_local_fixture_compatibility(app, client, fake_pey):
    app.state.onboarding_service = active_account_service(
        SimpleNamespace(id="ba_sim_fixture", pey_account_id=None, simulated=True)
    )
    response = post_sale(
        client,
        sale_payload("pey"),
        "simulated-pair-routing",
        **{"X-Tenant-Id": "tenant-simulado"},
    )
    assert response.status_code == 200, response.text
    assert fake_pey.qrs[response.json()["qrId"]]["bankAccountId"] == "ba_sim_fixture"


def test_legacy_sales_enforce_sell_and_fiado_permissions(client, fake_pey, db):
    create_test_employee(db, 20, "Sin Ventas", can_sell=0, can_fiado=1)
    create_test_employee(db, 21, "Sin Fiado", can_sell=1, can_fiado=0)
    customer = create_customer(client, "Cliente Permisos")

    for method in ("cash", "pey"):
        denied = client.post("/api/sales", json={**sale_payload(method), "employeeId": 20})
        assert denied.status_code == 403
    denied_fiado_sell = client.post(
        "/api/sales",
        json={**sale_payload("fiado", customer_id=customer["id"]), "employeeId": 20},
    )
    assert denied_fiado_sell.status_code == 403
    denied_fiado_permission = client.post(
        "/api/sales",
        json={**sale_payload("fiado", customer_id=customer["id"]), "employeeId": 21},
    )
    assert denied_fiado_permission.status_code == 403

    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM fiado_entries").fetchone()[0] == 0
    assert fake_pey.qrs == {}
    assert db.execute("SELECT stock_milli FROM products WHERE id = 1").fetchone()[0] == 24000


def test_owner_bypasses_employee_permission_flags(client, db):
    create_test_employee(
        db, 22, "Dueña Flags", role="owner", can_sell=0, can_fiado=0
    )
    customer = create_customer(client, "Cliente Dueña")
    cash = client.post("/api/sales", json={**sale_payload("cash"), "employeeId": 22})
    fiado = client.post(
        "/api/sales",
        json={**sale_payload("fiado", customer_id=customer["id"]), "employeeId": 22},
    )
    assert cash.status_code == 200, cash.text
    assert fiado.status_code == 200, fiado.text


def test_legacy_fiado_requires_active_customer_and_available_credit(client, db):
    inactive = create_customer(client, "Cliente Inactivo")
    deactivated = client.patch(
        f"/api/fiado/customers/{inactive['id']}",
        json={"active": False},
        headers={"X-Employee-Id": "1"},
    )
    assert deactivated.status_code == 200
    denied = client.post(
        "/api/sales", json=sale_payload("fiado", customer_id=inactive["id"])
    )
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "CUSTOMER_INACTIVE"

    limited = create_customer(client, "Cliente Limitado")
    limited_response = client.patch(
        f"/api/fiado/customers/{limited['id']}",
        json={"creditLimitCents": 2000},
        headers={"X-Employee-Id": "1"},
    )
    assert limited_response.status_code == 200
    first = client.post(
        "/api/sales", json=sale_payload("fiado", customer_id=limited["id"])
    )
    assert first.status_code == 200, first.text
    over_limit = client.post(
        "/api/sales", json=sale_payload("fiado", customer_id=limited["id"])
    )
    assert over_limit.status_code == 409
    assert over_limit.json()["detail"]["code"] == "CREDIT_LIMIT_EXCEEDED"
    assert over_limit.json()["detail"]["availableCreditCents"] == 200

    assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM fiado_entries").fetchone()[0] == 1
    assert db.execute("SELECT stock_milli FROM products WHERE id = 1").fetchone()[0] == 23000


def test_legacy_abono_rejects_overpayment_without_negative_balance(client, db):
    customer = create_customer(client, "Cliente Abono")
    sale = client.post(
        "/api/sales", json=sale_payload("fiado", customer_id=customer["id"])
    )
    assert sale.status_code == 200

    overpayment = client.post(
        f"/api/fiado/customers/{customer['id']}/abono",
        json={"amountCents": 1801, "employeeId": 2},
    )
    assert overpayment.status_code == 409
    assert overpayment.json()["detail"]["code"] == "OVERPAYMENT"
    assert client.get(f"/api/fiado/customers/{customer['id']}").json()[
        "balanceCents"
    ] == 1800
    assert db.execute(
        "SELECT COUNT(*) FROM fiado_entries WHERE kind = 'payment'"
    ).fetchone()[0] == 0

    payoff = client.post(
        f"/api/fiado/customers/{customer['id']}/abono",
        json={"amountCents": 1800, "employeeId": 2},
    )
    assert payoff.status_code == 200
    assert payoff.json()["balanceCents"] == 0
    further = client.post(
        f"/api/fiado/customers/{customer['id']}/abono",
        json={"amountCents": 1, "employeeId": 2},
    )
    assert further.status_code == 409
    assert client.get(f"/api/fiado/customers/{customer['id']}").json()[
        "balanceCents"
    ] == 0
