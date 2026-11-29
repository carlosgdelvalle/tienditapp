"""Regression coverage for cumulative receipts and canceled-order approval."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server.purchasing import ensure_purchasing_schema
from server.routes_purchasing import register as register_purchasing
from server.tests.test_purchasing import _issued_po, _receipt, _supplier, hdr

pytestmark = pytest.mark.usefixtures("staff")


@pytest.fixture
def purchasing_client(app):
    register_purchasing(app)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def purchasing_db(app, db):
    ensure_purchasing_schema(db)
    return db


def test_sequential_receipts_track_cumulative_approved_surplus(
    purchasing_client, purchasing_db
):
    client = purchasing_client
    db = purchasing_db
    supplier = _supplier(client)
    po = _issued_po(client, supplier["id"], product_id=1, qty_milli=10000)
    stock_before = db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0]

    first = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="sequential-1",
        client_receipt_id="sequential-receipt-1",
    )
    assert first["receipt"]["lines"][0]["discrepancyMilli"] == -2000
    approved = client.post(
        f"/api/receipts/{first['receipt']['id']}/approve", headers=hdr(1)
    )
    assert approved.status_code == 200, approved.text

    second = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="sequential-2",
        client_receipt_id="sequential-receipt-2",
    )
    line = second["receipt"]["lines"][0]
    assert line["orderedMilli"] == 10000
    assert line["qtyMilli"] == 8000
    # 8 already approved + 8 in this receipt = 16 against 10 ordered.
    assert line["discrepancyMilli"] == 6000
    assert second["case"]["kind"] == "discrepancy"
    assert "recibidas 16000, ordenadas 10000 (+6000)" in second["case"]["detail"]

    approved = client.post(
        f"/api/receipts/{second['receipt']['id']}/approve", headers=hdr(1)
    )
    assert approved.status_code == 200, approved.text
    po_line = db.execute(
        "SELECT received_milli FROM po_lines WHERE purchase_order_id = ?",
        (po["id"],),
    ).fetchone()
    assert po_line["received_milli"] == 16000
    assert db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0] == stock_before + 16000
    assert db.execute(
        "SELECT status FROM purchase_orders WHERE id = ?", (po["id"],)
    ).fetchone()[0] == "received"


def test_second_receipt_and_approval_replays_do_not_double_count(
    purchasing_client, purchasing_db
):
    client = purchasing_client
    db = purchasing_db
    supplier = _supplier(client)
    po = _issued_po(client, supplier["id"], product_id=1, qty_milli=10000)

    first = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="replay-1",
        client_receipt_id="replay-receipt-1",
    )
    response = client.post(
        f"/api/receipts/{first['receipt']['id']}/approve", headers=hdr(1)
    )
    assert response.status_code == 200, response.text
    second = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="replay-2",
        client_receipt_id="replay-receipt-2",
    )
    receipt_id = second["receipt"]["id"]

    replay = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="replay-2",
        client_receipt_id="replay-receipt-2",
    )
    assert replay["duplicate"] is True
    assert replay["idempotent"] is True
    assert replay["receipt"]["id"] == receipt_id
    assert replay["receipt"]["lines"][0]["discrepancyMilli"] == 6000
    assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 2

    first_approval = client.post(
        f"/api/receipts/{receipt_id}/approve", headers=hdr(1)
    )
    assert first_approval.status_code == 200, first_approval.text
    assert first_approval.json()["duplicate"] is False
    approved_po_line = db.execute(
        "SELECT received_milli FROM po_lines WHERE purchase_order_id = ?",
        (po["id"],),
    ).fetchone()[0]
    approved_stock = db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0]
    approved_movements = db.execute(
        "SELECT COUNT(*) FROM inventory_movements WHERE reason = 'receipt'"
    ).fetchone()[0]

    repeated_approval = client.post(
        f"/api/receipts/{receipt_id}/approve", headers=hdr(1)
    )
    assert repeated_approval.status_code == 200, repeated_approval.text
    assert repeated_approval.json()["duplicate"] is True
    assert db.execute(
        "SELECT received_milli FROM po_lines WHERE purchase_order_id = ?",
        (po["id"],),
    ).fetchone()[0] == approved_po_line
    assert db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0] == approved_stock
    assert db.execute(
        "SELECT COUNT(*) FROM inventory_movements WHERE reason = 'receipt'"
    ).fetchone()[0] == approved_movements


def test_two_awaiting_receipts_reconcile_discrepancy_at_approval(
    purchasing_client, purchasing_db
):
    client = purchasing_client
    db = purchasing_db
    supplier = _supplier(client)
    po = _issued_po(client, supplier["id"], product_id=1, qty_milli=10000)

    first = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="both-awaiting-1",
        client_receipt_id="both-awaiting-receipt-1",
    )
    second = _receipt(
        client,
        po["id"],
        qty_milli=8000,
        shipment_ref="both-awaiting-2",
        client_receipt_id="both-awaiting-receipt-2",
    )
    assert first["receipt"]["lines"][0]["discrepancyMilli"] == -2000
    assert second["receipt"]["lines"][0]["discrepancyMilli"] == -2000
    second_case_id = second["case"]["id"]

    approved_first = client.post(
        f"/api/receipts/{first['receipt']['id']}/approve", headers=hdr(1)
    )
    assert approved_first.status_code == 200, approved_first.text
    assert approved_first.json()["receipt"]["lines"][0]["discrepancyMilli"] == -2000

    approved_second = client.post(
        f"/api/receipts/{second['receipt']['id']}/approve", headers=hdr(1)
    )
    assert approved_second.status_code == 200, approved_second.text
    receipt = approved_second.json()["receipt"]
    assert receipt["lines"][0]["discrepancyMilli"] == 6000
    discrepancy_cases = [
        case for case in receipt["cases"] if case["kind"] == "discrepancy"
    ]
    assert len(discrepancy_cases) == 1
    case = discrepancy_cases[0]
    assert case["id"] == second_case_id
    assert case["status"] == "open"
    assert case["resolvedAt"] is None
    assert "recibidas 16000, ordenadas 10000 (+6000)" in case["detail"]
    assert db.execute(
        "SELECT received_milli FROM po_lines WHERE purchase_order_id = ?",
        (po["id"],),
    ).fetchone()[0] == 16000

    replayed = client.post(
        f"/api/receipts/{second['receipt']['id']}/approve", headers=hdr(1)
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["duplicate"] is True
    assert replayed.json()["receipt"] == receipt
    assert db.execute(
        "SELECT COUNT(*) FROM receipt_cases WHERE receipt_id = ? AND kind = 'discrepancy'",
        (second["receipt"]["id"],),
    ).fetchone()[0] == 1
    assert db.execute(
        "SELECT COUNT(*) FROM inventory_movements WHERE reason = 'receipt'"
    ).fetchone()[0] == 2


def test_cancel_after_receipt_blocks_approval_without_side_effects(
    purchasing_client, purchasing_db
):
    client = purchasing_client
    db = purchasing_db
    supplier = _supplier(client)
    po = _issued_po(client, supplier["id"], product_id=1, qty_milli=10000)
    body = _receipt(
        client,
        po["id"],
        qty_milli=5000,
        shipment_ref="cancel-before-approval",
    )
    receipt_id = body["receipt"]["id"]
    canceled = client.post(
        f"/api/purchase-orders/{po['id']}/cancel", headers=hdr(1)
    )
    assert canceled.status_code == 200, canceled.text

    stock_before = db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0]
    response = client.post(f"/api/receipts/{receipt_id}/approve", headers=hdr(1))
    assert response.status_code == 409, response.text
    assert "cancelada" in response.json()["detail"]

    receipt = db.execute(
        "SELECT status, approved_at, approved_by FROM receipts WHERE id = ?",
        (receipt_id,),
    ).fetchone()
    assert tuple(receipt) == ("awaiting_approval", None, None)
    line = db.execute(
        "SELECT unit_cost_cents, purchase_cost_cents FROM receipt_lines "
        "WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchone()
    assert tuple(line) == (None, None)
    assert db.execute(
        "SELECT received_milli FROM po_lines WHERE purchase_order_id = ?",
        (po["id"],),
    ).fetchone()[0] == 0
    assert db.execute(
        "SELECT stock_milli FROM products WHERE id = 1"
    ).fetchone()[0] == stock_before
    assert db.execute(
        "SELECT COUNT(*) FROM inventory_movements WHERE reason = 'receipt'"
    ).fetchone()[0] == 0
