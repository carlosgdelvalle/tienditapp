"""Regression coverage for refunds, CoDi funds and cost attribution."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import analytics as an
from server.db import STORE_ID, connect, initialize_db
from server.purchasing import (
    approve_receipt,
    create_purchase_order,
    create_receipt,
    create_supplier,
    ensure_purchasing_schema,
    issue_purchase_order,
)
from server.routes_analytics import register as register_analytics


@pytest.fixture
def aconn(settings):
    initialize_db(settings.db_path, seed_catalog=settings.seed_catalog)
    conn = connect(settings.db_path)
    ensure_purchasing_schema(conn)
    an.ensure_analytics_schema(conn)
    yield conn
    conn.close()


@pytest.fixture
def analytics_client(app):
    register_analytics(app)
    with TestClient(app) as test_client:
        yield test_client


def _role_hdr(role: str = "finance") -> dict[str, str]:
    return {"X-Platform-Role": role}


def _bill(client: TestClient, amount_cents: int) -> dict:
    response = client.post(
        "/api/analytics/subscriptions",
        json={"amountCents": amount_cents},
        headers=_role_hdr(),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _refund(
    client: TestClient,
    billed: dict,
    *,
    amount_cents: int | None = None,
    include_amount: bool = True,
    operation_key: str | None = None,
    key_in_body: bool = False,
    reason: str | None = None,
):
    body = {"chargeId": billed["charge"]["id"], "reason": reason}
    if include_amount:
        body["amountCents"] = amount_cents
    headers = _role_hdr()
    if operation_key is not None:
        if key_in_body:
            body["operationKey"] = operation_key
        else:
            headers["Idempotency-Key"] = operation_key
    return client.post(
        f"/api/analytics/subscriptions/{billed['subscription']['id']}/refund",
        json=body,
        headers=headers,
    )


def _revenue(client: TestClient) -> dict:
    response = client.get("/api/analytics/subscriptions", headers=_role_hdr())
    assert response.status_code == 200, response.text
    return response.json()["revenue"]


def _approved_receipt(conn, *, qty_milli: int, unit_cost_cents: int = 1000) -> None:
    supplier = create_supplier(conn, store_id=STORE_ID, name="Proveedor costos", now=900.0)
    po = create_purchase_order(
        conn,
        store_id=STORE_ID,
        supplier_id=supplier["id"],
        lines=[{"productId": 1, "qtyMilli": qty_milli, "unitCostCents": unit_cost_cents}],
        employee_id=1,
        now=910.0,
    )
    issue_purchase_order(conn, store_id=STORE_ID, po_id=po["id"], now=920.0)
    receipt = create_receipt(
        conn,
        store_id=STORE_ID,
        purchase_order_id=po["id"],
        lines=[{"productId": 1, "qtyMilli": qty_milli}],
        employee_id=1,
        now=930.0,
    )
    approve_receipt(
        conn,
        store_id=STORE_ID,
        receipt_id=receipt["receipt"]["id"],
        approved_by=1,
        now=1000.0,
    )


def _sale(
    conn,
    *,
    sale_id: str,
    qty_milli: int,
    unit_price_cents: int,
    status: str,
    payment_method: str = "cash",
    created_at: float,
    charged_cents: int | None = None,
) -> int:
    line_total = unit_price_cents * qty_milli // 1000
    conn.execute(
        """INSERT INTO sales
               (id, store_id, employee_id, created_at, status, payment_method,
                total_cents, charged_cents)
           VALUES (?, ?, 1, ?, ?, ?, ?, ?)""",
        (
            sale_id,
            STORE_ID,
            created_at,
            status,
            payment_method,
            line_total,
            line_total if charged_cents is None else charged_cents,
        ),
    )
    conn.execute(
        """INSERT INTO sale_items
               (sale_id, product_id, name, unit, qty_milli, unit_price_cents,
                line_total_cents)
           VALUES (?, 1, 'Producto', 'pieza', ?, ?, ?)""",
        (sale_id, qty_milli, unit_price_cents, line_total),
    )
    return line_total


def test_refund_custom_charge_defaults_to_remaining_and_replays(analytics_client):
    billed = _bill(analytics_client, 5000)

    partial = _refund(
        analytics_client,
        billed,
        amount_cents=2000,
        operation_key="refund-partial",
        reason="parcial",
    )
    assert partial.status_code == 200, partial.text
    assert partial.json()["refund"]["amountCents"] == 2000

    replay = _refund(
        analytics_client,
        billed,
        amount_cents=2000,
        operation_key="refund-partial",
        reason="parcial",
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["refund"]["id"] == partial.json()["refund"]["id"]

    conflict = _refund(
        analytics_client,
        billed,
        amount_cents=2000,
        operation_key="refund-partial",
        reason="otro motivo",
    )
    assert conflict.status_code == 409, conflict.text

    remainder = _refund(
        analytics_client,
        billed,
        include_amount=False,
        operation_key="refund-remainder",
        key_in_body=True,
    )
    assert remainder.status_code == 200, remainder.text
    assert remainder.json()["refund"]["amountCents"] == 3000

    remainder_replay = _refund(
        analytics_client,
        billed,
        include_amount=False,
        operation_key="refund-remainder",
        key_in_body=True,
    )
    assert remainder_replay.status_code == 200, remainder_replay.text
    assert remainder_replay.json()["refund"]["id"] == remainder.json()["refund"]["id"]
    assert _revenue(analytics_client) == {
        "grossCents": 5000,
        "refundsCents": 5000,
        "netCents": 0,
        "chargeCount": 1,
        "refundCount": 2,
    }


def test_refund_cumulative_cap_and_exact_remaining(analytics_client):
    billed = _bill(analytics_client, 5000)
    partial = _refund(analytics_client, billed, amount_cents=3000)
    assert partial.status_code == 200, partial.text

    over = _refund(analytics_client, billed, amount_cents=2001)
    assert over.status_code == 409, over.text
    assert _revenue(analytics_client)["refundsCents"] == 3000

    exact = _refund(analytics_client, billed, amount_cents=2000)
    assert exact.status_code == 200, exact.text
    assert _revenue(analytics_client)["refundsCents"] == 5000

    beyond_full = _refund(analytics_client, billed, amount_cents=1)
    assert beyond_full.status_code == 409, beyond_full.text
    assert _revenue(analytics_client)["refundCount"] == 2


@pytest.mark.parametrize("amount_cents", [0, -1])
def test_refund_rejects_non_positive_amount(analytics_client, amount_cents):
    billed = _bill(analytics_client, 5000)
    response = _refund(analytics_client, billed, amount_cents=amount_cents)
    assert response.status_code == 400, response.text
    assert _revenue(analytics_client)["refundsCents"] == 0
    assert _revenue(analytics_client)["refundCount"] == 0


def test_live_reconciliation_separates_demo_sale_total_from_collected_funds(aconn):
    _sale(
        aconn,
        sale_id="demo-paid",
        qty_milli=1000,
        unit_price_cents=2200,
        charged_cents=1,
        status="paid_pey",
        payment_method="pey",
        created_at=1000.0,
    )
    _sale(
        aconn,
        sale_id="demo-pending",
        qty_milli=1000,
        unit_price_cents=300,
        charged_cents=1,
        status="pending",
        payment_method="pey",
        created_at=1100.0,
    )

    result = an.sales_reconciliation(aconn, STORE_ID)
    assert result["recordedSaleTotalCents"] == 2500
    assert result["codiSaleTotalCents"] == 2500
    assert result["confirmedSaleTotalCents"] == 2200
    assert result["confirmedCents"] == 1
    assert result["confirmedFundsCents"] == 1
    assert result["collectedCents"] == 1
    assert result["pendingCodiCents"] == 300
    assert result["confirmedPercentCodiAmount"] == 88.0
    assert result["saleAmountBasis"] == "saleTotalCents"
    assert result["fundsBasis"] == "chargedCentsForVerifiedPaidPeySales"


@pytest.mark.parametrize("excluded_status", ["pending", "failed", "canceled"])
def test_cost_basis_ignores_excluded_sale_before_valid_paid_line(aconn, excluded_status):
    _approved_receipt(aconn, qty_milli=2000)
    _sale(
        aconn,
        sale_id="excluded-sale",
        qty_milli=1000,
        unit_price_cents=2000,
        status=excluded_status,
        created_at=1500.0,
    )
    _sale(
        aconn,
        sale_id="valid-paid-sale",
        qty_milli=2000,
        unit_price_cents=2000,
        status="paid_cash",
        created_at=2000.0,
    )

    report = an.gross_margin_report(aconn, STORE_ID)
    assert report["netSalesCents"] == 4000
    assert report["attributableCostCents"] == 2000
    assert report["grossMarginCents"] == 2000
    assert report["coverage"]["lines"] == {
        "known": 1,
        "unknown": 0,
        "offlineConflict": 0,
        "total": 1,
    }
    snapshots = aconn.execute(
        "SELECT sale_id, cost_status, line_cost_cents FROM sale_cost_snapshots"
    ).fetchall()
    assert len(snapshots) == 1
    assert snapshots[0]["sale_id"] == "valid-paid-sale"
    assert snapshots[0]["cost_status"] == "known"
    assert snapshots[0]["line_cost_cents"] == 2000
