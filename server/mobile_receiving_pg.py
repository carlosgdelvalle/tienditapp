"""Linked purchase orders and receipts using the PostgreSQL inventory ledger."""

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from .auth_routes import IdentityContext, SessionContext, require_owner
from .business_pg import PG_INT_MAX
from .mobile_inventory_pg import (
    inventory_transaction, mobile_actor, product_row, run_intent, timestamp, validate_qty,
)

router = APIRouter(prefix="/api/mobile/{tenant_id}/inventory/v2")


def receiving_actor(request: Request, ctx: IdentityContext = Depends(mobile_actor)):
    if not request.app.state.inventory_receiving:
        raise HTTPException(404, "Recepción aún no está habilitada.")
    return ctx


class Line(BaseModel):
    productId: UUID
    quantityMilli: int = Field(gt=0, le=PG_INT_MAX, strict=True)


class OrderLine(Line):
    unitCostCents: int | None = Field(None, ge=0, le=PG_INT_MAX, strict=True)


class Order(BaseModel):
    supplier: str | None = Field(None, min_length=1, max_length=120)
    supplierId: UUID | None = None
    lines: list[OrderLine] = Field(min_length=1, max_length=100)


class ReceiptLine(Line):
    damagedMilli: int = Field(0, ge=0, le=PG_INT_MAX, strict=True)


class Receipt(BaseModel):
    shipmentRef: str = Field(min_length=1, max_length=120)
    lines: list[ReceiptLine] = Field(min_length=1, max_length=100)


class Approval(BaseModel):
    excessReason: str = Field("", max_length=180)


class Supplier(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    contact: str | None = Field(None, max_length=160)
    active: bool = True


class InvoiceLine(BaseModel):
    productId: UUID
    quantityMilli: int = Field(gt=0, le=100 * PG_INT_MAX, strict=True)
    unitCostCents: int = Field(ge=0, le=PG_INT_MAX, strict=True)


class Invoice(BaseModel):
    reference: str = Field(min_length=1, max_length=120)
    invoiceDate: date
    receiptIds: list[UUID] = Field(min_length=1, max_length=100)
    subtotalCents: int = Field(ge=0, le=9_007_199_254_740_991, strict=True)
    lines: list[InvoiceLine] = Field(min_length=1, max_length=100)


def supplier_name(value):
    return " ".join(value.split())


def supplier_payload(row):
    return {"id": str(row["id"]), "name": row["name"], "contact": row["contact"], "active": row["active"]}


def distinct_lines(lines):
    if len({line.productId for line in lines}) != len(lines):
        raise HTTPException(422, "Registra una sola cantidad por producto.")
    return sorted(lines, key=lambda line: line.productId)


def order_row(cur, order_id, *, lock=False):
    cur.execute("SELECT * FROM purchase_orders WHERE id = %s" + (" FOR UPDATE" if lock else ""), (order_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Pedido no encontrado.")
    return row


def order_lines(cur, order_id, owner):
    cur.execute(
        """SELECT l.*, p.name,
                  COALESCE(t.received, 0) AS received, COALESCE(t.damaged, 0) AS damaged
           FROM purchase_order_lines l JOIN products p ON (p.tenant_id, p.id) = (l.tenant_id, l.product_id)
           LEFT JOIN LATERAL (
               SELECT sum(rl.qty_milli - rl.damaged_milli) AS received, sum(rl.damaged_milli) AS damaged
               FROM receipt_lines rl JOIN receipts r ON (r.tenant_id, r.id) = (rl.tenant_id, rl.receipt_id)
               WHERE r.tenant_id = l.tenant_id AND r.purchase_order_id = l.order_id
                 AND r.status = 'approved' AND rl.product_id = l.product_id
           ) t ON TRUE
           WHERE l.order_id = %s ORDER BY lower(p.name), l.product_id""",
        (order_id,),
    )
    return [
        {"productId": str(row["product_id"]), "name": row["name"], "unit": row["unit"],
         "orderedMilli": row["qty_milli"], "receivedMilli": row["received"], "damagedMilli": row["damaged"],
         "pendingMilli": max(0, row["qty_milli"] - row["received"]),
         **({"unitCostCents": row["unit_cost_cents"]} if owner else {})}
        for row in cur.fetchall()
    ]


@router.get("/orders")
def orders(request: Request, tenant_id: UUID, ctx: IdentityContext = Depends(receiving_actor)):
    with inventory_transaction(request, tenant_id, ctx) as (cur, role):
        cur.execute(
            """SELECT id, supplier_name, status, created_at FROM purchase_orders
               WHERE status IN ('issued', 'partial', 'received') OR (%s AND status IN ('draft', 'canceled'))
               ORDER BY created_at DESC, id DESC""", (role == "owner",),
        )
        return {"items": [{"id": str(row["id"]), "supplier": row["supplier_name"],
                           "status": row["status"], "createdAt": timestamp(row["created_at"])}
                          for row in cur.fetchall()]}


@router.post("/orders")
def create_order(request: Request, tenant_id: UUID, body: Order,
                 key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(receiving_actor)):
    lines = distinct_lines(body.lines)
    supplier = body.supplier.strip() if body.supplier is not None else None
    if bool(supplier) == bool(body.supplierId):
        raise HTTPException(422, "Selecciona el proveedor o escribe su nombre.")
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        def apply():
            name = supplier
            if body.supplierId is not None:
                cur.execute("SELECT name, active FROM purchase_suppliers WHERE id=%s FOR SHARE", (body.supplierId,))
                selected = cur.fetchone()
                if selected is None:
                    raise HTTPException(404, "Proveedor no encontrado.")
                if not selected["active"]:
                    raise HTTPException(409, "El proveedor está archivado.")
                name = selected["name"]
            prepared = []
            for line in lines:
                product = product_row(cur, line.productId, lock=True)
                if not product["tracked"]:
                    raise HTTPException(422, "El pedido requiere productos con inventario.")
                validate_qty(line.quantityMilli, product)
                prepared.append((line, product["unit"]))
            cur.execute(
                """INSERT INTO purchase_orders (tenant_id, supplier_name, supplier_id, created_by)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (tenant_id, name, body.supplierId, ctx.user.id),
            )
            order_id = cur.fetchone()["id"]
            cur.executemany(
                """INSERT INTO purchase_order_lines (tenant_id, order_id, product_id, qty_milli, unit_cost_cents, unit)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [(tenant_id, order_id, line.productId, line.quantityMilli, line.unitCostCents, unit)
                 for line, unit in prepared],
            )
            return 201, {"id": str(order_id), "status": "draft"}
        # Keep the fingerprint of orders submitted by previous versions.
        source = {"supplierId": str(body.supplierId)} if body.supplierId is not None else {"supplier": supplier}
        return run_intent(cur, tenant_id, ctx.user.id, key, {
            "action": "order", **source, "lines": [line.model_dump(mode="json") for line in lines],
        }, apply)


@router.post("/orders/{order_id}/issue")
def issue_order(request: Request, tenant_id: UUID, order_id: UUID,
                ctx: IdentityContext = Depends(receiving_actor)):
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        row = order_row(cur, order_id, lock=True)
        if row["status"] == "draft":
            if not order_lines(cur, order_id, False):
                raise HTTPException(409, "Agrega productos antes de emitir el pedido.")
            cur.execute("UPDATE purchase_orders SET status = 'issued', issued_at = now() WHERE id = %s", (order_id,))
        elif row["status"] != "issued":
            raise HTTPException(409, "El pedido ya cambió de estado.")
        return {"id": str(order_id), "status": "issued"}


@router.get("/orders/{order_id}")
def order_detail(request: Request, tenant_id: UUID, order_id: UUID,
                 ctx: IdentityContext = Depends(receiving_actor)):
    with inventory_transaction(request, tenant_id, ctx) as (cur, role):
        row = order_row(cur, order_id)
        if role != "owner" and row["status"] in {"draft", "canceled"}:
            raise HTTPException(404, "Pedido no encontrado.")
        lines = order_lines(cur, order_id, role == "owner")
        cur.execute(
            """SELECT r.*, inventory_actor_name(r.tenant_id, r.created_by) AS actor,
                      inventory_actor_name(r.tenant_id, r.approved_by) AS approver
               FROM receipts r WHERE r.purchase_order_id = %s ORDER BY r.created_at DESC, r.id DESC""",
            (order_id,),
        )
        receipts = [
            {"id": str(r["id"]), "status": r["status"], "shipmentRef": r["shipment_ref"],
             "createdAt": timestamp(r["created_at"]), "approvedAt": timestamp(r["approved_at"]),
             "actor": r["actor"], "approver": r["approver"], "excessReason": r["excess_reason"]}
            for r in cur.fetchall()
        ]
        cur.execute(
            """SELECT rl.receipt_id, rl.product_id, rl.qty_milli, rl.damaged_milli FROM receipt_lines rl
               JOIN receipts r ON (r.tenant_id, r.id) = (rl.tenant_id, rl.receipt_id)
               WHERE r.purchase_order_id = %s ORDER BY rl.product_id""", (order_id,),
        )
        receipts_by_id = {receipt["id"]: receipt for receipt in receipts}
        for line in cur.fetchall():
            receipts_by_id[str(line["receipt_id"])].setdefault("lines", []).append({
                "productId": str(line["product_id"]), "quantityMilli": line["qty_milli"],
                "damagedMilli": line["damaged_milli"], "acceptedMilli": line["qty_milli"] - line["damaged_milli"],
            })
        result = {"id": str(order_id), "supplier": row["supplier_name"], "status": row["status"],
                  "items": lines, "receipts": receipts}
        if role == "owner":
            result["supplierId"] = row["supplier_id"]
            result["invoices"] = order_invoices(cur, order_id)
        return result


@router.post("/orders/{order_id}/receipts")
def create_receipt(request: Request, tenant_id: UUID, order_id: UUID, body: Receipt,
                   key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(receiving_actor)):
    lines = distinct_lines(body.lines)
    if not (reference := body.shipmentRef.strip()):
        raise HTTPException(422, "Escribe la referencia de la entrega.")
    with inventory_transaction(request, tenant_id, ctx, write=True) as (cur, _):
        def apply():
            row = order_row(cur, order_id, lock=True)
            if row["status"] not in {"issued", "partial"}:
                raise HTTPException(409, "El pedido no admite más recepciones.")
            units = {line["productId"]: line["unit"] for line in order_lines(cur, order_id, False)}
            for line in lines:
                if str(line.productId) not in units:
                    raise HTTPException(422, "El producto no pertenece al pedido.")
                if line.damagedMilli > line.quantityMilli:
                    raise HTTPException(422, "La cantidad dañada no puede superar la entregada.")
                validate_qty(line.quantityMilli, {"unit": units[str(line.productId)]})
                validate_qty(line.damagedMilli, {"unit": units[str(line.productId)]})
            cur.execute(
                """INSERT INTO receipts (tenant_id, purchase_order_id, created_by, shipment_ref)
                   VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
                (tenant_id, order_id, ctx.user.id, reference),
            )
            receipt = cur.fetchone()
            if not receipt:
                return 409, {"code": "DUPLICATE_SHIPMENT", "message": "La entrega ya fue registrada."}
            cur.executemany(
                """INSERT INTO receipt_lines (tenant_id, receipt_id, product_id, qty_milli, damaged_milli)
                   VALUES (%s, %s, %s, %s, %s)""",
                [(tenant_id, receipt["id"], line.productId, line.quantityMilli, line.damagedMilli) for line in lines],
            )
            return 201, {"id": str(receipt["id"]), "status": "awaiting_approval"}
        return run_intent(cur, tenant_id, ctx.user.id, key, {
            "action": "receipt", "orderId": str(order_id), "shipmentRef": reference,
            "lines": [line.model_dump(mode="json", exclude_defaults=True) for line in lines],
        }, apply)


@router.post("/receipts/{receipt_id}/approve")
def approve_receipt(request: Request, tenant_id: UUID, receipt_id: UUID, body: Approval,
                    key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(receiving_actor)):
    reason = body.excessReason.strip()
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        def apply():
            cur.execute("SELECT purchase_order_id FROM receipts WHERE id = %s", (receipt_id,))
            receipt = cur.fetchone()
            if not receipt:
                raise HTTPException(404, "Recepción no encontrada.")
            order_id = receipt["purchase_order_id"]
            order = order_row(cur, order_id, lock=True)
            cur.execute("SELECT status FROM receipts WHERE id = %s FOR UPDATE", (receipt_id,))
            if cur.fetchone()["status"] == "approved":
                return 200, {"id": str(receipt_id), "status": "approved", "orderStatus": order["status"]}
            if order["status"] not in {"issued", "partial", "received"}:
                raise HTTPException(409, "El pedido ya no se puede recibir.")
            requested = {line["productId"]: line for line in order_lines(cur, order_id, False)}
            cur.execute("""SELECT product_id, qty_milli - damaged_milli AS accepted
                           FROM receipt_lines WHERE receipt_id = %s ORDER BY product_id""",
                        (receipt_id,))
            lines = cur.fetchall()
            if not lines:
                raise HTTPException(409, "La recepción no contiene productos.")
            excess = any(line["accepted"] > requested[str(line["product_id"])]["pendingMilli"] for line in lines)
            if excess and not reason:
                # This validation has no effect. The owner may add an explicit decision.
                raise HTTPException(409, detail={"code": "EXCESS_REASON_REQUIRED", "message": "Escribe el motivo para aprobar el excedente."})
            cur.execute("SELECT set_config('app.cost_receipt_id',%s,true)", (str(receipt_id),))
            for line in lines:
                product_id, quantity = line["product_id"], line["accepted"]
                if not quantity:
                    continue
                product = product_row(cur, product_id, lock=True)
                if not product["tracked"] or product["unit"] != requested[str(product_id)]["unit"]:
                    raise HTTPException(409, "La unidad o el seguimiento del producto cambió.")
                if product["stock_milli"] + quantity > PG_INT_MAX:
                    raise HTTPException(422, "La recepción supera el máximo permitido.")
                cur.execute("UPDATE products SET stock_milli = stock_milli + %s WHERE id = %s", (quantity, product_id))
                cur.execute(
                    """INSERT INTO inventory_movements
                       (tenant_id, product_id, delta_milli, reason, employee_id, receipt_id)
                       VALUES (%s, %s, %s, 'receipt', %s, %s)""",
                    (tenant_id, product_id, quantity, ctx.user.id, receipt_id),
                )
            cur.execute("SELECT set_config('app.cost_receipt_id','',true)")
            cur.execute(
                """UPDATE receipts SET status = 'approved', approved_at = now(), approved_by = %s,
                   excess_reason = %s WHERE id = %s""",
                (ctx.user.id, reason if excess else None, receipt_id),
            )
            remaining = order_lines(cur, order_id, False)
            status = "partial" if any(line["pendingMilli"] for line in remaining) else "received"
            cur.execute(
                """UPDATE purchase_orders SET status = %s,
                   received_at = CASE WHEN %s = 'received' THEN COALESCE(received_at, now()) ELSE NULL END
                   WHERE id = %s""",
                (status, status, order_id),
            )
            return 200, {"id": str(receipt_id), "status": "approved", "orderStatus": status}
        return run_intent(cur, tenant_id, ctx.user.id, key, {
            "action": "approve", "receiptId": str(receipt_id), "excessReason": reason,
        }, apply)


@router.post("/orders/{order_id}/cancel")
def cancel_order(request: Request, tenant_id: UUID, order_id: UUID,
                 ctx: IdentityContext = Depends(receiving_actor)):
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        row = order_row(cur, order_id, lock=True)
        if row["status"] == "received":
            raise HTTPException(409, "El pedido ya se recibió por completo.")
        cur.execute("SELECT 1 FROM receipts WHERE purchase_order_id = %s AND status = 'awaiting_approval'", (order_id,))
        if cur.fetchone():
            raise HTTPException(409, "Revisa las recepciones pendientes antes de cancelar.")
        cur.execute("UPDATE purchase_orders SET status='canceled' WHERE id=%s", (order_id,))
        return {"id": str(order_id), "status": "canceled"}


# Browser and Android use the same order/receipt state transitions and ledger.
console_router = APIRouter(prefix="/api/owner/purchases")


def browser_receiving(request: Request, owner: SessionContext = Depends(require_owner)):
    if not request.app.state.inventory_receiving:
        raise HTTPException(404, "Compras aún no está habilitado.")
    user = request.app.state.identity_service.get_user(owner.user_id)
    if user is None:
        raise HTTPException(401, "Vuelve a iniciar sesión.")
    return UUID(owner.tenant_id), IdentityContext(user, owner.session)


@console_router.get("/suppliers")
def browser_suppliers(request: Request, actor=Depends(browser_receiving)):
    tenant, ctx = actor
    with inventory_transaction(request, tenant, ctx, owner=True) as (cur, _):
        cur.execute("SELECT id,name,contact,active FROM purchase_suppliers ORDER BY active DESC,lower(name),id")
        return {"items": [supplier_payload(row) for row in cur.fetchall()]}


@console_router.post("/suppliers")
def browser_create_supplier(request: Request, body: Supplier,
                            key: UUID = Header(alias="Idempotency-Key"), actor=Depends(browser_receiving)):
    tenant, ctx = actor
    name = supplier_name(body.name)
    contact = (body.contact or "").strip() or None
    if not name:
        raise HTTPException(422, "Escribe el nombre del proveedor.")
    with inventory_transaction(request, tenant, ctx, write=True, owner=True) as (cur, _):
        def apply():
            cur.execute("""INSERT INTO purchase_suppliers(tenant_id,name,contact,active)
                           VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id,name,contact,active""",
                        (tenant,name,contact,body.active))
            if (row := cur.fetchone()) is None:
                raise HTTPException(409, "Ya existe un proveedor con ese nombre.")
            return 201, supplier_payload(row)
        return run_intent(cur, tenant, ctx.user.id, key, {
            "action": "supplier", "name": name, "contact": contact, "active": body.active,
        }, apply)


@console_router.patch("/suppliers/{supplier_id}")
def browser_edit_supplier(request: Request, supplier_id: UUID, body: Supplier, actor=Depends(browser_receiving)):
    tenant, ctx = actor
    name = supplier_name(body.name)
    if not name:
        raise HTTPException(422, "Escribe el nombre del proveedor.")
    with inventory_transaction(request, tenant, ctx, write=True, owner=True) as (cur, _):
        try:
            cur.execute("""UPDATE purchase_suppliers SET name=%s,contact=%s,active=%s WHERE id=%s
                           RETURNING id,name,contact,active""",
                        (name,(body.contact or "").strip() or None,body.active,supplier_id))
        except UniqueViolation:
            raise HTTPException(409, "Ya existe un proveedor con ese nombre.") from None
        if (row := cur.fetchone()) is None:
            raise HTTPException(404, "Proveedor no encontrado.")
        return supplier_payload(row)


def order_invoices(cur, order_id):
    cur.execute("""SELECT id, reference, invoice_date AS "invoiceDate", subtotal_cents AS "subtotalCents",
                          inventory_actor_name(tenant_id,recorded_by) AS actor
                   FROM purchase_invoices WHERE order_id=%s ORDER BY recorded_at,id""", (order_id,))
    invoices = {row["id"]: {**row, "receiptIds": [], "lines": []} for row in cur.fetchall()}
    if not invoices:
        return []
    cur.execute("""SELECT invoice_id,receipt_id FROM purchase_invoice_receipts
                   WHERE order_id=%s ORDER BY receipt_id""", (order_id,))
    for row in cur.fetchall():
        invoices[row["invoice_id"]]["receiptIds"].append(row["receipt_id"])
    cur.execute("""SELECT i.invoice_id, i.product_id AS "productId", i.qty_milli AS "quantityMilli",
                          i.unit_cost_cents AS "unitCostCents", o.unit_cost_cents AS "orderedUnitCostCents"
                   FROM purchase_invoice_lines i JOIN purchase_order_lines o
                     ON (o.tenant_id,o.order_id,o.product_id)=(i.tenant_id,i.order_id,i.product_id)
                   WHERE i.order_id=%s ORDER BY i.product_id""", (order_id,))
    for row in cur.fetchall():
        invoices[row.pop("invoice_id")]["lines"].append(row)
    return list(invoices.values())


def matched_invoice_lines(cur, order_id, receipts, lines):
    cur.execute("""SELECT r.id,r.status,m.invoice_id FROM receipts r LEFT JOIN purchase_invoice_receipts m
                     ON (m.tenant_id,m.order_id,m.receipt_id)=(r.tenant_id,r.purchase_order_id,r.id)
                   WHERE r.purchase_order_id=%s AND r.id=ANY(%s)""", (order_id,receipts))
    selected = cur.fetchall()
    if len(selected) != len(receipts):
        raise HTTPException(404, "Alguna recepción no pertenece al pedido.")
    if any(row["status"] != "approved" or row["invoice_id"] is not None for row in selected):
        raise HTTPException(409, "Selecciona recepciones aprobadas que aún no tengan factura.")
    cur.execute("""SELECT o.product_id,o.unit,o.unit_cost_cents,p.name,
                          sum(rl.qty_milli-rl.damaged_milli) AS accepted
                   FROM receipt_lines rl JOIN purchase_order_lines o
                     ON (o.tenant_id,o.product_id)=(rl.tenant_id,rl.product_id) AND o.order_id=%s
                   JOIN products p ON (p.tenant_id,p.id)=(o.tenant_id,o.product_id)
                   WHERE rl.receipt_id=ANY(%s)
                   GROUP BY o.product_id,o.unit,o.unit_cost_cents,p.name
                   HAVING sum(rl.qty_milli-rl.damaged_milli)>0""", (order_id,receipts))
    expected = {row["product_id"]:row for row in cur.fetchall()}
    if not expected or set(expected) != {line.productId for line in lines}:
        raise HTTPException(409, "Incluye todos los productos aceptados de las recepciones seleccionadas.")
    for line in lines:
        row = expected[line.productId]
        validate_qty(line.quantityMilli, row)
        if line.quantityMilli != row["accepted"]:
            raise HTTPException(409, f"La cantidad facturada de {row['name']} debe coincidir con la aceptada.")
        if row["unit_cost_cents"] is not None and line.unitCostCents != row["unit_cost_cents"]:
            raise HTTPException(409, f"El costo unitario de {row['name']} difiere del pedido.")
    return "matched" if all(row["unit_cost_cents"] is not None for row in expected.values()) else "quantity_only"


@console_router.post("/orders/{order_id}/invoices")
def browser_create_invoice(request: Request, order_id: UUID, body: Invoice,
                           key: UUID = Header(alias="Idempotency-Key"), actor=Depends(browser_receiving)):
    tenant, ctx = actor
    reference = body.reference.strip()
    if not reference:
        raise HTTPException(422, "Escribe el folio de la factura.")
    lines = distinct_lines(body.lines)
    receipts = sorted(set(body.receiptIds))
    if len(receipts) != len(body.receiptIds):
        raise HTTPException(422, "Selecciona cada recepción una sola vez.")
    subtotal = sum((line.quantityMilli * line.unitCostCents + 500) // 1000 for line in lines)
    if subtotal != body.subtotalCents:
        raise HTTPException(422, "El subtotal sin impuestos debe coincidir con las líneas de la factura.")

    with inventory_transaction(request, tenant, ctx, write=True, owner=True) as (cur, _):
        def apply():
            order = order_row(cur, order_id, lock=True)
            match = matched_invoice_lines(cur, order_id, receipts, lines)
            supplier_key = (f"id:{order['supplier_id']}" if order["supplier_id"] else
                            "name:" + supplier_name(order["supplier_name"]).casefold())
            cur.execute("""INSERT INTO purchase_invoices
                               (tenant_id,order_id,supplier_key,reference,invoice_date,subtotal_cents,recorded_by)
                           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                        (tenant,order_id,supplier_key,reference,body.invoiceDate,body.subtotalCents,ctx.user.id))
            if (row := cur.fetchone()) is None:
                raise HTTPException(409, "Ya existe una factura de este proveedor con ese folio.")
            invoice = row["id"]
            cur.executemany("""INSERT INTO purchase_invoice_receipts (tenant_id,order_id,invoice_id,receipt_id)
                               VALUES (%s,%s,%s,%s)""", [(tenant,order_id,invoice,receipt) for receipt in receipts])
            cur.executemany("""INSERT INTO purchase_invoice_lines
                               (tenant_id,order_id,invoice_id,product_id,qty_milli,unit_cost_cents)
                               VALUES (%s,%s,%s,%s,%s,%s)""",
                            [(tenant,order_id,invoice,line.productId,line.quantityMilli,line.unitCostCents) for line in lines])
            return 201, {"id": str(invoice), "match": match}
        return run_intent(cur, tenant, ctx.user.id, key, {
            "action":"purchase-invoice", "orderId":str(order_id), "reference":reference,
            "receiptIds":[str(receipt) for receipt in receipts], "invoiceDate":body.invoiceDate.isoformat(),
            "subtotalCents":body.subtotalCents, "lines":[line.model_dump(mode="json") for line in lines],
        }, apply)


@console_router.get("/orders")
def browser_orders(request: Request, actor=Depends(browser_receiving)):
    return orders(request, *actor)


@console_router.get("/follow-up")
def browser_purchase_followup(
    request: Request, state: Literal["open", "stalled"] = "open",
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
    actor=Depends(browser_receiving),
):
    tenant, ctx = actor
    with inventory_transaction(request, tenant, ctx, owner=True) as (cur, _):
        cur.execute("""WITH orders_due AS (
            SELECT o.id, o.supplier_name AS supplier, o.status,
                   greatest(o.created_at, o.issued_at, max(r.created_at)) AS last_activity
            FROM purchase_orders o LEFT JOIN receipts r
              ON (r.tenant_id, r.purchase_order_id) = (o.tenant_id, o.id)
            WHERE o.status IN ('issued','partial')
              AND EXISTS (SELECT FROM purchase_order_lines l
                          WHERE (l.tenant_id,l.order_id) = (o.tenant_id,o.id))
            GROUP BY o.id
        )
        SELECT id,supplier,status,last_activity AS "lastActivityAt",
               last_activity <= now() - interval '7 days' AS stalled
        FROM orders_due WHERE NOT %s OR last_activity <= now() - interval '7 days'
        ORDER BY last_activity,id LIMIT %s OFFSET %s""", (state == "stalled", limit + 1, offset))
        rows = cur.fetchall()
    return {"items": rows[:limit], "hasMore": len(rows) > limit}


@console_router.post("/orders")
def browser_create_order(request: Request, body: Order, key: UUID = Header(alias="Idempotency-Key"),
                         actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return create_order(request, tenant, body, key, ctx)


@console_router.get("/orders/{order_id}")
def browser_order(request: Request, order_id: UUID, actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return order_detail(request, tenant, order_id, ctx)


@console_router.post("/orders/{order_id}/issue")
def browser_issue(request: Request, order_id: UUID, actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return issue_order(request, tenant, order_id, ctx)


@console_router.post("/orders/{order_id}/cancel")
def browser_cancel(request: Request, order_id: UUID, actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return cancel_order(request, tenant, order_id, ctx)


@console_router.post("/orders/{order_id}/receipts")
def browser_receive(request: Request, order_id: UUID, body: Receipt, key: UUID = Header(alias="Idempotency-Key"),
                    actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return create_receipt(request, tenant, order_id, body, key, ctx)


@console_router.post("/receipts/{receipt_id}/approve")
def browser_approve(request: Request, receipt_id: UUID, body: Approval, key: UUID = Header(alias="Idempotency-Key"),
                    actor=Depends(browser_receiving)):
    tenant, ctx = actor
    return approve_receipt(request, tenant, receipt_id, body, key, ctx)
