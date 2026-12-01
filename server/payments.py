"""Payment application and inventory movement rules.

apply_payment is the only function that marks a PEY sale as paid. Callers
must wrap it in a BEGIN IMMEDIATE transaction (see db.write_transaction).
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

FINAL_PAID_STATUSES = {"paid_cash", "paid_pey", "credit"}


def append_note(current: str | None, addition: str | None) -> str | None:
    if not addition:
        return current
    if not current:
        return addition
    if addition in current:
        return current
    return f"{current} | {addition}"


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    value = abs(int(cents))
    return sign + "$" + str(value // 100) + "." + str(value % 100).zfill(2)


def decrement_inventory(
    conn: sqlite3.Connection,
    sale_id: str,
    employee_id: int,
    *,
    now: float | None = None,
    allow_oversell: bool = False,
) -> None:
    """Decrement stock for a paid sale.

    A limited product with insufficient stock either raises the pre-payment
    stock_conflict (default, used by the online checkout before money changes
    hands) or, when allow_oversell is set for an already-settled payment,
    honors the sale anyway and records the shortage.

    allow_oversell=True is reserved for payments that cannot be unwound: a
    verified CoDi webhook/reconciliation and an offline cash sale whose cash
    was already accepted. Those decrements take stock below zero and write an
    inventory_movements row with reason='sale_oversell' so the shortage stays
    auditable by sale and product instead of being corrected silently.

    The check and the decrement run inside the caller's BEGIN IMMEDIATE
    transaction (see db.write_transaction), so two tills serialize atomically.
    Unlimited products keep their historical behavior: a movement row is
    written, stock is untouched.
    """

    from .outbox import SyncError  # deferred: outbox imports this module

    now = time.time() if now is None else now
    items = conn.execute(
        "SELECT product_id, qty_milli FROM sale_items WHERE sale_id = ? ORDER BY id",
        (sale_id,),
    ).fetchall()
    for item in items:
        product = conn.execute(
            "SELECT stock_milli, unlimited_stock FROM products WHERE id = ?",
            (item["product_id"],),
        ).fetchone()
        if product is None:
            continue
        overselling = (
            not product["unlimited_stock"]
            and int(product["stock_milli"]) < int(item["qty_milli"])
        )
        if overselling and not allow_oversell:
            # A product that has already been sold and is now short is the
            # last-unit conflict: a second till selling beyond the last piece.
            # A brand-new, never-sold item keeps the demo's historical
            # negative-stock allowance (there is no prior sale to race against).
            sold_before = conn.execute(
                "SELECT 1 FROM inventory_movements "
                "WHERE product_id = ? AND reason IN ('sale', 'sale_oversell') LIMIT 1",
                (item["product_id"],),
            ).fetchone()
            if sold_before is not None:
                raise SyncError(
                    "stock_conflict",
                    "Inventario insuficiente: otra caja vendió la última pieza",
                )
        if not product["unlimited_stock"]:
            conn.execute(
                "UPDATE products SET stock_milli = stock_milli - ? "
                "WHERE id = ? AND unlimited_stock = 0",
                (item["qty_milli"], item["product_id"]),
            )
        reason = "sale_oversell" if overselling else "sale"
        conn.execute(
            """INSERT INTO inventory_movements
               (product_id, delta_milli, reason, sale_id, employee_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (item["product_id"], -item["qty_milli"], reason, sale_id, employee_id, now),
        )


def restore_inventory(
    conn: sqlite3.Connection,
    sale_id: str,
    employee_id: int,
    *,
    now: float | None = None,
) -> None:
    now = time.time() if now is None else now
    items = conn.execute(
        "SELECT product_id, qty_milli FROM sale_items WHERE sale_id = ? ORDER BY id",
        (sale_id,),
    ).fetchall()
    for item in items:
        conn.execute(
            "UPDATE products SET stock_milli = stock_milli + ? WHERE id = ? AND unlimited_stock = 0",
            (item["qty_milli"], item["product_id"]),
        )
        conn.execute(
            """INSERT INTO inventory_movements
               (product_id, delta_milli, reason, sale_id, employee_id, created_at)
               VALUES (?, ?, 'cancel', ?, ?, ?)""",
            (item["product_id"], item["qty_milli"], sale_id, employee_id, now),
        )


def record_payment(
    conn: sqlite3.Connection,
    *,
    tx_id: str,
    sale_id: str,
    amount_cents: int,
    source: str,
    applied: bool,
    received_at: float,
) -> None:
    conn.execute(
        """INSERT INTO payments
           (tx_id, sale_id, amount_cents, method, source, applied, received_at)
           VALUES (?, ?, ?, 'pey', ?, ?, ?)""",
        (tx_id, sale_id, amount_cents, source, 1 if applied else 0, received_at),
    )


def apply_payment(
    conn: sqlite3.Connection,
    *,
    sale_id: str,
    transaction_id: str,
    amount_cents: int,
    source: str,
    received_at: float | None = None,
) -> dict[str, Any]:
    """Apply one verified PEY transaction exactly once.

    Returns an outcome plus the current sale row. An extra payment on an
    already paid sale, or a payment on a canceled sale, is still written to
    the payments table with applied=0 instead of being dropped.
    """

    now = time.time() if received_at is None else received_at
    sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    if sale is None:
        return {"outcome": "unknown_sale", "sale": None, "applied": False}

    duplicate = conn.execute(
        "SELECT 1 FROM payments WHERE tx_id = ?", (transaction_id,)
    ).fetchone()
    if duplicate is not None:
        return {"outcome": "duplicate_transaction", "sale": sale, "applied": False}

    status = sale["status"]

    if status == "canceled":
        record_payment(
            conn,
            tx_id=transaction_id,
            sale_id=sale_id,
            amount_cents=amount_cents,
            source=source,
            applied=False,
            received_at=now,
        )
        note = append_note(
            sale["note"],
            f"Pago tardío PEY {_money(amount_cents)} (tx {transaction_id}) "
            "registrado sin aplicar: la venta está cancelada.",
        )
        conn.execute("UPDATE sales SET note = ? WHERE id = ?", (note, sale_id))
        return {
            "outcome": "late_payment",
            "sale": conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone(),
            "applied": False,
        }

    if status in FINAL_PAID_STATUSES:
        record_payment(
            conn,
            tx_id=transaction_id,
            sale_id=sale_id,
            amount_cents=amount_cents,
            source=source,
            applied=False,
            received_at=now,
        )
        note = append_note(
            sale["note"],
            f"Pago extra PEY {_money(amount_cents)} (tx {transaction_id}) "
            "registrado sin aplicar: la venta ya estaba pagada.",
        )
        conn.execute("UPDATE sales SET note = ? WHERE id = ?", (note, sale_id))
        return {
            "outcome": "extra_payment",
            "sale": conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone(),
            "applied": False,
        }

    if amount_cents != sale["charged_cents"]:
        record_payment(
            conn,
            tx_id=transaction_id,
            sale_id=sale_id,
            amount_cents=amount_cents,
            source=source,
            applied=False,
            received_at=now,
        )
        note = append_note(
            sale["note"],
            f"Pago PEY {_money(amount_cents)} (tx {transaction_id}) no coincide "
            f"con el cobro de {_money(sale['charged_cents'])}; por conciliar.",
        )
        conn.execute(
            "UPDATE sales SET status = 'por_conciliar', note = ? WHERE id = ?",
            (note, sale_id),
        )
        return {
            "outcome": "amount_mismatch",
            "sale": conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone(),
            "applied": False,
        }

    record_payment(
        conn,
        tx_id=transaction_id,
        sale_id=sale_id,
        amount_cents=amount_cents,
        source=source,
        applied=True,
        received_at=now,
    )

    note = sale["note"]
    if status == "por_conciliar":
        note = append_note(
            note,
            f"Conciliada con pago PEY {_money(amount_cents)} (tx {transaction_id}).",
        )
    elif status == "expired":
        note = append_note(
            note,
            f"Pago PEY recibido después de expirar el QR (tx {transaction_id}).",
        )

    conn.execute(
        """UPDATE sales
           SET status = 'paid_pey', pey_tx_id = ?, paid_at = ?, note = ?
           WHERE id = ?""",
        (transaction_id, now, note, sale_id),
    )
    decrement_inventory(conn, sale_id, sale["employee_id"], now=now, allow_oversell=True)

    return {
        "outcome": "applied",
        "sale": conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone(),
        "applied": True,
    }


def apply_payment_pg(cursor, *, sale_id, transaction_id, amount_cents, source):
    """Settle a verified CoDi payment in the caller's tenant transaction."""
    cursor.execute(
        "SELECT * FROM sales WHERE id = %s AND payment_method = 'pey' FOR UPDATE",
        (sale_id,),
    )
    sale = cursor.fetchone()
    if sale is None:
        return "unknown_sale"
    status = sale["status"]
    if status in FINAL_PAID_STATUSES:
        outcome = "extra_payment"
    elif status in {"canceled", "failed"}:
        outcome = "late_payment"
    elif amount_cents != sale["charged_cents"]:
        outcome = "amount_mismatch"
    else:
        outcome = "applied"
    cursor.execute(
        """INSERT INTO payments (tenant_id, tx_id, sale_id, amount_cents, method, source, applied)
           VALUES (%s, %s, %s, %s, 'pey', %s, %s) ON CONFLICT (tx_id) DO NOTHING RETURNING id""",
        (sale["tenant_id"], transaction_id, sale_id, amount_cents, source, outcome == "applied"),
    )
    if cursor.fetchone() is None:
        return "duplicate_transaction"
    if outcome == "amount_mismatch":
        cursor.execute(
            "UPDATE sales SET status = 'por_conciliar', note = %s WHERE id = %s",
            ("El importe recibido difiere del importe del QR.", sale_id),
        )
    if outcome != "applied":
        return outcome
    cursor.execute(
        """SELECT p.id, p.stock_milli, p.kind, p.unlimited_stock, i.qty_milli
           FROM sale_items i JOIN products p ON (p.tenant_id, p.id) = (i.tenant_id, i.product_id)
           WHERE i.sale_id = %s ORDER BY p.id FOR UPDATE OF p""",
        (sale_id,),
    )
    for line in cursor.fetchall():
        if line["unlimited_stock"] or line["kind"] != "producto":
            continue
        quantity = line["qty_milli"]
        reason = "sale_oversell" if line["stock_milli"] < quantity else "sale"
        # Preserve the confirmed payment and variance even at the storage floor.
        delta = max(-quantity, -(2**31) - line["stock_milli"])
        cursor.execute("UPDATE products SET stock_milli = stock_milli + %s WHERE id = %s", (delta, line["id"]))
        cursor.execute(
            """INSERT INTO inventory_movements (tenant_id, product_id, delta_milli, reason, sale_id, employee_id)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (sale["tenant_id"], line["id"], delta, reason, sale_id, sale["employee_id"]),
        )
    cursor.execute(
        """UPDATE sales SET status = 'paid_pey', pey_tx_id = %s, paid_at = now(), note = NULL
           WHERE id = %s""",
        (transaction_id, sale_id),
    )
    return outcome
