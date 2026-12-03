"""Owner operations backed by the existing tenant-scoped PostgreSQL ledgers.

The audited operations are extracted into reusable functions so the employee
router can exercise the exact same ledgers and idempotency rules without
widening their authorization.
"""

import csv
import io
import re
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, model_validator

from .auth_routes import SessionContext, require_export_owner, require_owner
from .business_pg import PG_INT_MAX, read_catalog, tracks_stock
from .db_pg import set_tenant_context
from .till_pg import lock_drawer

router = APIRouter(prefix="/api/owner")


@contextmanager
def _transaction(request: Request, tenant_id: str, user_id: str, *, snapshot: bool = False):
    with request.app.state.pool.connection() as conn:
        if snapshot:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_tenant_context(conn, tenant_id=tenant_id, user_id=user_id)
        with conn.cursor(row_factory=dict_row) as cursor:
            yield cursor


def _lock_intent(cursor, tenant_id: str, domain: str, key: UUID) -> UUID:
    row_id = uuid5(UUID(tenant_id), f"{domain}:{key}")
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(row_id),))
    return row_id


class StockAdjust(BaseModel):
    expectedStockMilli: int = Field(ge=-PG_INT_MAX - 1, le=PG_INT_MAX)
    stockMilli: int = Field(ge=0, le=PG_INT_MAX)
    reason: str = Field(min_length=1, max_length=200)


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class CustomerContact(BaseModel):
    phone: str = Field("", max_length=24)
    remindersConsent: bool = False


class AmountNote(BaseModel):
    amountCents: int = Field(gt=0, le=PG_INT_MAX)
    note: str = Field(min_length=1, max_length=200)


class CreditTerms(BaseModel):
    creditLimitCents: int | None = Field(ge=0, le=PG_INT_MAX)
    dueDays: int | None = Field(ge=0, le=3650)


class FiadoCharge(AmountNote):
    dueDate: date | None = None


class FiadoOverrideReason(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class FiadoOverride(FiadoCharge, FiadoOverrideReason):
    pass


class FiadoEntryCreate(FiadoCharge):
    kind: Literal["charge", "payment"]
    paymentMethod: Literal["cash", "transfer"] | None = None
    settleBalance: bool = False

    @model_validator(mode="after")
    def validate_payment(self):
        if self.kind == "payment" and self.dueDate is not None:
            raise ValueError("El vencimiento sólo se aplica a un cargo.")
        if self.kind == "charge" and self.paymentMethod is not None:
            raise ValueError("El método de pago sólo se aplica a un abono.")
        if self.settleBalance and self.paymentMethod is None:
            raise ValueError("Elige el método de pago para liquidar el saldo.")
        return self


_SIGNED_AMOUNT = "CASE WHEN kind = 'charge' THEN amount_cents ELSE -amount_cents END"


def _note(body: AmountNote) -> str:
    note = body.note.strip()
    if not note:
        raise HTTPException(400, "Escribe un concepto para el registro.")
    return note


def _fiado_actor(cursor, tenant_id, user_id, *, owner_only=False):
    cursor.execute("SELECT public.lock_fiado_actor(%s, %s, %s) AS allowed", (tenant_id, user_id, owner_only))
    if not cursor.fetchone()["allowed"]:
        raise HTTPException(403, "Tu permiso de fiado cambió.")


def _tenant_zone(cursor, tenant_id) -> ZoneInfo:
    cursor.execute("SELECT timezone FROM tenants WHERE id=%s", (tenant_id,))
    try:
        return ZoneInfo(cursor.fetchone()["timezone"])
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo("America/Mexico_City")


def _due_at(cursor, tenant_id, requested, due_days):
    if requested is None and due_days is None:
        return None
    zone = _tenant_zone(cursor, tenant_id)
    today = datetime.now(zone).date()
    due_date = requested if requested is not None else today + timedelta(days=due_days)
    if not today <= due_date < date.max:
        raise HTTPException(422, "El vencimiento debe ser hoy o una fecha futura.")
    return datetime.combine(due_date, time.min, zone)


def _above_limit(customer, balance, amount):
    limit = customer["credit_limit_cents"]
    return limit is not None and balance + amount > limit


def _override_reason(body):
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, "Escribe el motivo de la autorización.")
    return reason


def _customer(cursor, customer_id: UUID, *, for_update: bool = False):
    query = """SELECT id, name, credit_limit_cents, due_days, phone, reminders_consent
               FROM fiado_customers WHERE id = %s AND active"""
    cursor.execute(query + (" FOR UPDATE" if for_update else ""), (customer_id,))
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Cliente no encontrado.")
    return row


def _balance(cursor, customer_id: UUID) -> int:
    cursor.execute(f"SELECT COALESCE(SUM({_SIGNED_AMOUNT}), 0) AS balance FROM fiado_entries WHERE customer_id = %s", (customer_id,))
    return cursor.fetchone()["balance"]


def _entry(row) -> dict:
    return {
        "id": str(row["id"]), "amountCents": row["amount_cents"],
        "note": row["note"], "createdAt": row["created_at"].timestamp(),
    }


# ---------------------------------------------------------------------------
# Shared audited operations (owner and employee routers reuse these)
# ---------------------------------------------------------------------------


def list_inventory(request: Request, tenant_id: str, user_id: str) -> dict:
    with _transaction(request, tenant_id, user_id, snapshot=True) as cursor:
        items = read_catalog(cursor)
        cursor.execute(
            """SELECT m.id, p.name, m.delta_milli, m.reason, m.created_at
               FROM inventory_movements m
               JOIN products p ON (p.tenant_id, p.id) = (m.tenant_id, m.product_id)
               ORDER BY m.created_at DESC, m.id DESC LIMIT 50"""
        )
        movements = [
            {
                "id": str(row["id"]), "name": row["name"],
                "deltaMilli": row["delta_milli"], "reason": row["reason"],
                "createdAt": row["created_at"].timestamp(),
            }
            for row in cursor.fetchall()
        ]
    return {"items": items, "total": len(items), "movements": movements}


def adjust_stock(
    request: Request, tenant_id: str, user_id: str,
    product_id: UUID, body: StockAdjust, key: UUID,
) -> dict:
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(400, "Escribe el motivo del ajuste.")
    reason = "Ajuste: " + reason
    delta = body.stockMilli - body.expectedStockMilli
    if delta > PG_INT_MAX:
        raise HTTPException(400, "El ajuste supera el máximo permitido por movimiento.")
    with _transaction(request, tenant_id, user_id) as cursor:
        movement_id = _lock_intent(cursor, tenant_id, "inventory", key)
        cursor.execute(
            "SELECT stock_milli, unlimited_stock, kind FROM products WHERE id = %s FOR UPDATE",
            (product_id,),
        )
        product = cursor.fetchone()
        if product is None:
            raise HTTPException(404, "Producto no encontrado.")
        cursor.execute(
            "SELECT product_id, delta_milli, reason, employee_id FROM inventory_movements WHERE id = %s",
            (movement_id,),
        )
        existing = cursor.fetchone()
        if existing:
            if (existing["product_id"], existing["delta_milli"], existing["reason"], str(existing["employee_id"])) != (
                product_id, delta, reason, user_id,
            ):
                raise HTTPException(409, "El intento guardado corresponde a otro ajuste.")
            return {"productId": str(product_id), "stockMilli": product["stock_milli"], "duplicate": True}
        if not tracks_stock(product):
            raise HTTPException(409, "Este artículo no lleva inventario.")
        if product["stock_milli"] != body.expectedStockMilli:
            raise HTTPException(409, "La existencia cambió. Actualiza el inventario antes de guardar.")
        if delta:
            cursor.execute("UPDATE products SET stock_milli = %s WHERE id = %s", (body.stockMilli, product_id))
            cursor.execute(
                """INSERT INTO inventory_movements
                   (id, tenant_id, product_id, delta_milli, reason, employee_id)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (movement_id, tenant_id, product_id, delta, reason, user_id),
            )
    return {"productId": str(product_id), "stockMilli": body.stockMilli, "duplicate": False}


def list_customers(request: Request, tenant_id: str, user_id: str) -> dict:
    with _transaction(request, tenant_id, user_id) as cursor:
        cursor.execute(
            f"""SELECT c.id, c.name, COALESCE(SUM({_SIGNED_AMOUNT}), 0) AS balance_cents
                FROM fiado_customers c
                LEFT JOIN fiado_entries e ON (e.tenant_id, e.customer_id) = (c.tenant_id, c.id)
                WHERE c.active
                GROUP BY c.id ORDER BY lower(c.name), c.id"""
        )
        return {"items": [
            {"id": str(row["id"]), "name": row["name"], "balanceCents": row["balance_cents"]}
            for row in cursor.fetchall()
        ]}


@router.post("/fiado/customers")
def add_customer(
    request: Request,
    body: CustomerCreate,
    key: UUID = Header(alias="Idempotency-Key"),
    ctx: SessionContext = Depends(require_owner),
):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Escribe el nombre del cliente.")
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cursor:
        customer_id = _lock_intent(cursor, ctx.tenant_id, "fiado-customer", key)
        cursor.execute("SELECT name FROM fiado_customers WHERE id = %s", (customer_id,))
        existing = cursor.fetchone()
        if existing and existing["name"] != name:
            raise HTTPException(409, "El intento guardado corresponde a otro cliente.")
        if not existing:
            cursor.execute(
                "INSERT INTO fiado_customers (id, tenant_id, name) VALUES (%s, %s, %s)",
                (customer_id, ctx.tenant_id, name),
            )
        return {"id": str(customer_id), "name": name}


def customer_detail(request: Request, tenant_id: str, user_id: str, customer_id: UUID) -> dict:
    with _transaction(request, tenant_id, user_id) as cursor:
        customer = _customer(cursor, customer_id)
        zone = _tenant_zone(cursor, tenant_id)
        cursor.execute(
            f"""SELECT id, kind, amount_cents, note, created_at, payment_method, due_at, override_reason,
                       inventory_actor_name(tenant_id, override_by) AS approver,
                       SUM({_SIGNED_AMOUNT}) OVER () AS balance
                FROM fiado_entries WHERE customer_id = %s
                ORDER BY created_at DESC, id DESC LIMIT 50""",
            (customer_id,),
        )
        entries = cursor.fetchall()
        cursor.execute("SELECT max(sent_at) AS last FROM fiado_reminders WHERE customer_id=%s", (customer_id,))
        last_reminder = cursor.fetchone()["last"]
        cursor.execute("""SELECT id, amount_cents AS "amountCents", note, due_at, created_at AS "createdAt",
                                 inventory_actor_name(tenant_id, employee_id) AS requester
                          FROM fiado_drafts WHERE customer_id=%s AND credit_override_requested AND status='pending'
                          ORDER BY created_at,id LIMIT 30""", (customer_id,))
        requests = cursor.fetchall()
        def local_date(value):
            return value.astimezone(zone).date() if value else None

        return {
            "id": str(customer_id), "name": customer["name"],
            "balanceCents": entries[0]["balance"] if entries else 0,
            "phone": customer["phone"], "remindersConsent": customer["reminders_consent"],
            "lastReminderAt": last_reminder,
            "creditLimitCents": customer["credit_limit_cents"], "dueDays": customer["due_days"],
            "overrideRequests": [{**{k: v for k, v in row.items() if k != "due_at"},
                                  "dueDate": local_date(row["due_at"])} for row in requests],
            "items": [{**_entry(row), "kind": row["kind"], "paymentMethod": row["payment_method"],
                       "dueDate": local_date(row["due_at"]), "overrideReason": row["override_reason"],
                       "approvedBy": row["approver"]} for row in entries],
        }


def add_fiado_entry(
    request: Request, tenant_id: str, user_id: str,
    customer_id: UUID, body: FiadoEntryCreate, key: UUID, *, owner_only: bool = False,
    override_reason: str | None = None,
) -> dict:
    note = _note(body)
    with _transaction(request, tenant_id, user_id) as cursor:
        if body.paymentMethod == "cash":
            lock_drawer(cursor, tenant_id)
        _fiado_actor(cursor, tenant_id, user_id, owner_only=owner_only or override_reason is not None)
        entry_id = _lock_intent(cursor, tenant_id, "fiado-entry", key)
        cursor.execute(
            """SELECT customer_id, kind, amount_cents, note, employee_id, payment_method, settles_balance,
                      requested_due_date, override_reason
               FROM fiado_entries WHERE id = %s""",
            (entry_id,),
        )
        existing = cursor.fetchone()
        if existing:
            recorded = (existing["customer_id"], existing["kind"], existing["amount_cents"], existing["note"],
                        str(existing["employee_id"]), existing["payment_method"], existing["settles_balance"],
                        existing["requested_due_date"], existing["override_reason"])
            if recorded != (customer_id, body.kind, body.amountCents, note, user_id,
                            body.paymentMethod, body.settleBalance, body.dueDate, override_reason):
                raise HTTPException(409, "El intento guardado corresponde a otro movimiento.")
            return {"id": str(entry_id)}
        customer = _customer(cursor, customer_id, for_update=True)
        balance = _balance(cursor, customer_id)
        if body.settleBalance and body.amountCents != balance:
            raise HTTPException(409, "El saldo cambió. Revisa el saldo antes de liquidarlo.")
        if body.kind == "payment" and body.amountCents > balance:
            raise HTTPException(409, "El abono excede el saldo pendiente.")
        exceeds_limit = body.kind == "charge" and _above_limit(customer, balance, body.amountCents)
        if exceeds_limit and override_reason is None:
            raise HTTPException(409, "El cargo excede el límite de fiado del cliente.")
        if override_reason is not None and not exceeds_limit:
            raise HTTPException(409, "El cargo ya cabe en el límite. Regístralo como cargo regular.")
        due_at = _due_at(cursor, tenant_id, body.dueDate, customer["due_days"]) if body.kind == "charge" else None
        cursor.execute(
            """INSERT INTO fiado_entries
               (id, tenant_id, customer_id, kind, amount_cents, note, employee_id, payment_method, settles_balance,
                due_at, requested_due_date, override_by, override_reason)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (entry_id, tenant_id, customer_id, body.kind, body.amountCents, note, user_id,
             body.paymentMethod, body.settleBalance, due_at, body.dueDate,
             user_id if override_reason is not None else None, override_reason),
        )
        if body.paymentMethod == "cash":
            cursor.execute(
                """INSERT INTO till_movements
                       (tenant_id, shift_id, actor_id, kind, tender, amount_cents, reason, occurred_at, fiado_entry_id)
                   SELECT tenant_id, id, %s, 'in', 'cash', %s, 'Abono a fiado', clock_timestamp(), %s
                   FROM till_shifts WHERE tenant_id = %s AND status = 'open'""",
                (user_id, body.amountCents, entry_id, tenant_id),
            )
            if not cursor.rowcount:
                raise HTTPException(409, "Abre un turno de caja para registrar un abono en efectivo.")
        return {"id": str(entry_id)}


def request_fiado_override(request, tenant_id, user_id, customer_id, body: FiadoCharge, key):
    note = _note(body)
    with _transaction(request, tenant_id, user_id) as cursor:
        _fiado_actor(cursor, tenant_id, user_id)
        draft_id = _lock_intent(cursor, tenant_id, "fiado-override-request", key)
        cursor.execute("""SELECT customer_id, employee_id, amount_cents, note, requested_due_date
                          FROM fiado_drafts WHERE id=%s AND credit_override_requested""", (draft_id,))
        existing = cursor.fetchone()
        if existing:
            recorded = (existing["customer_id"], str(existing["employee_id"]), existing["amount_cents"],
                        existing["note"], existing["requested_due_date"])
            if recorded != (customer_id, user_id, body.amountCents, note, body.dueDate):
                raise HTTPException(409, "El intento guardado corresponde a otra solicitud.")
        else:
            customer = _customer(cursor, customer_id, for_update=True)
            if not _above_limit(customer, _balance(cursor, customer_id), body.amountCents):
                raise HTTPException(409, "El cargo ya cabe en el límite. Regístralo como cargo regular.")
            due_at = _due_at(cursor, tenant_id, body.dueDate, customer["due_days"])
            cursor.execute("""INSERT INTO fiado_drafts
                              (id,tenant_id,customer_id,amount_cents,note,employee_id,due_at,
                               requested_due_date,credit_override_requested)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,true)""",
                           (draft_id, tenant_id, customer_id, body.amountCents, note, user_id, due_at, body.dueDate))
        return {"id": str(draft_id)}


@router.post("/fiado/customers/{customer_id}/override-requests/{draft_id}/approve")
def approve_fiado_override(customer_id: UUID, draft_id: UUID, body: FiadoOverrideReason,
                           request: Request, ctx: SessionContext = Depends(require_owner)):
    reason = _override_reason(body)
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cursor:
        _fiado_actor(cursor, ctx.tenant_id, ctx.user_id, owner_only=True)
        cursor.execute("""SELECT status FROM fiado_drafts
                          WHERE id=%s AND customer_id=%s AND credit_override_requested FOR UPDATE""",
                       (draft_id, customer_id))
        draft = cursor.fetchone()
        if draft is None:
            raise HTTPException(404, "Solicitud de fiado no encontrada.")
        if draft["status"] == "applied":
            cursor.execute("SELECT override_reason, override_by FROM fiado_entries WHERE id=%s", (draft_id,))
            prior = cursor.fetchone()
            if prior is None or (prior["override_reason"], str(prior["override_by"])) != (reason, ctx.user_id):
                raise HTTPException(409, "Esta solicitud ya fue autorizada.")
        elif draft["status"] == "pending":
            _customer(cursor, customer_id, for_update=True)
            cursor.execute("""INSERT INTO fiado_entries
                               (id,tenant_id,customer_id,kind,amount_cents,note,employee_id,due_at,
                                requested_due_date,override_by,override_reason,override_request_id)
                               SELECT id,tenant_id,customer_id,'charge',amount_cents,note,employee_id,due_at,
                                      requested_due_date,%s,%s,id FROM fiado_drafts WHERE id=%s""",
                           (ctx.user_id, reason, draft_id))
            cursor.execute("UPDATE fiado_drafts SET status='applied' WHERE id=%s", (draft_id,))
        else:
            raise HTTPException(409, "La solicitud ya no está pendiente.")
        return {"id": str(draft_id)}


@router.post("/fiado/customers/{customer_id}/overrides")
def record_fiado_override(customer_id: UUID, body: FiadoOverride, request: Request,
                          key: UUID = Header(alias="Idempotency-Key"), ctx: SessionContext = Depends(require_owner)):
    charge = FiadoEntryCreate(kind="charge", amountCents=body.amountCents, note=body.note, dueDate=body.dueDate)
    return add_fiado_entry(request, ctx.tenant_id, ctx.user_id, customer_id, charge, key,
                           owner_only=True, override_reason=_override_reason(body))


@router.patch("/fiado/customers/{customer_id}/credit-terms")
def save_credit_terms(customer_id: UUID, body: CreditTerms, request: Request,
                      ctx: SessionContext = Depends(require_owner)):
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cursor:
        _fiado_actor(cursor, ctx.tenant_id, ctx.user_id, owner_only=True)
        _customer(cursor, customer_id, for_update=True)
        cursor.execute("UPDATE fiado_customers SET credit_limit_cents=%s,due_days=%s WHERE id=%s",
                       (body.creditLimitCents, body.dueDays, customer_id))
    return body


@router.get("/fiado/export")
def export_fiado(request: Request, ctx: SessionContext = Depends(require_export_owner)):
    def lines():
        with _transaction(request, ctx.tenant_id, ctx.user_id, snapshot=True) as cur:
            zone = _tenant_zone(cur, ctx.tenant_id)
            with cur.connection.cursor(name="fiado_export", row_factory=dict_row) as batch:
                batch.execute("""SELECT customer_id,id,kind,amount_cents,payment_method,due_at,created_at,
                                        override_by IS NOT NULL AS authorized
                                 FROM fiado_entries ORDER BY created_at,id""")
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(["Cliente ID", "Movimiento ID", "Tipo", "Centavos MXN", "Método", "Vencimiento",
                                 "Fecha local", "Autorización"])
                yield "\ufeff" + buffer.getvalue()
                for row in batch:
                    buffer.seek(0)
                    buffer.truncate()
                    writer.writerow([row["customer_id"], row["id"], row["kind"], row["amount_cents"],
                                     row["payment_method"] or "",
                                     row["due_at"].astimezone(zone).date() if row["due_at"] else "",
                                     row["created_at"].astimezone(zone).isoformat(), "Sí" if row["authorized"] else ""])
                    yield buffer.getvalue()
    return StreamingResponse(lines(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="fiado.csv"', "Cache-Control": "no-store",
    })


@router.get("/expenses")
def list_expenses(request: Request, ctx: SessionContext = Depends(require_owner)):
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cursor:
        cursor.execute(
            """SELECT id, amount_cents, note, created_at, sum(amount_cents) OVER () AS total_cents
               FROM expenses ORDER BY created_at DESC, id DESC LIMIT 50"""
        )
        rows = cursor.fetchall()
        return {"items": [_entry(row) for row in rows], "totalCents": rows[0]["total_cents"] if rows else 0}


@router.post("/expenses")
def add_expense(
    request: Request,
    body: AmountNote,
    key: UUID = Header(alias="Idempotency-Key"),
    ctx: SessionContext = Depends(require_owner),
):
    note = _note(body)
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cursor:
        expense_id = _lock_intent(cursor, ctx.tenant_id, "expense", key)
        cursor.execute("SELECT amount_cents, note, employee_id FROM expenses WHERE id = %s", (expense_id,))
        existing = cursor.fetchone()
        if existing:
            if (existing["amount_cents"], existing["note"], str(existing["employee_id"])) != (
                body.amountCents, note, ctx.user_id,
            ):
                raise HTTPException(409, "El intento guardado corresponde a otro gasto.")
            return {"id": str(expense_id)}
        cursor.execute(
            "INSERT INTO expenses (id, tenant_id, employee_id, amount_cents, note) VALUES (%s, %s, %s, %s, %s)",
            (expense_id, ctx.tenant_id, ctx.user_id, body.amountCents, note),
        )
        return {"id": str(expense_id)}


# ---------------------------------------------------------------------------
# Owner routes
# ---------------------------------------------------------------------------


@router.get("/inventory")
def inventory(request: Request, ctx: SessionContext = Depends(require_owner)):
    return list_inventory(request, ctx.tenant_id, ctx.user_id)


@router.post("/inventory/{product_id}/adjust")
def adjust_stock_route(
    product_id: UUID,
    body: StockAdjust,
    request: Request,
    key: UUID = Header(alias="Idempotency-Key"),
    ctx: SessionContext = Depends(require_owner),
):
    return adjust_stock(request, ctx.tenant_id, ctx.user_id, product_id, body, key)


@router.get("/fiado/customers")
def list_customers_route(request: Request, ctx: SessionContext = Depends(require_owner)):
    return list_customers(request, ctx.tenant_id, ctx.user_id)


@router.get("/fiado/portfolio")
def fiado_portfolio(
    request: Request, ctx: SessionContext = Depends(require_owner),
    q: str = Query("", max_length=120), unpaid_days: int | None = None, pending_override: bool = False,
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
):
    if unpaid_days not in (None, 7, 30, 60):
        raise HTTPException(422, "Selecciona 7, 30 o 60 días.")
    with _transaction(request, ctx.tenant_id, ctx.user_id, snapshot=True) as cur:
        cur.execute(f"""
            WITH customers AS (
                SELECT c.id, c.name, coalesce(sum({_SIGNED_AMOUNT}), 0) AS balance,
                       max(e.created_at) FILTER (WHERE e.kind='payment') AS last_payment,
                       min(e.created_at) FILTER (WHERE e.kind='charge') AS first_charge
                FROM fiado_customers c LEFT JOIN fiado_entries e
                  ON (e.tenant_id, e.customer_id)=(c.tenant_id, c.id)
                WHERE c.active GROUP BY c.id
            ), results AS (
                SELECT id,name,last_payment,coalesce(p.pending,0) AS pending_override
                FROM customers LEFT JOIN (
                    SELECT customer_id, count(*) AS pending FROM fiado_drafts
                    WHERE credit_override_requested AND status='pending' GROUP BY customer_id
                ) p ON p.customer_id=customers.id
                WHERE (%s = '' OR strpos(lower(name), lower(%s)) > 0) AND (
                    %s::int IS NULL OR (balance > 0 AND coalesce(last_payment,first_charge) <= now() - %s * interval '1 day')
                ) AND (NOT %s OR p.pending > 0)
                ORDER BY lower(name),id LIMIT %s OFFSET %s
            )
            SELECT
                (SELECT count(*) FROM customers WHERE balance > 0) AS "customersWithDebt",
                (SELECT coalesce(sum(balance),0) FROM customers WHERE balance > 0) AS "outstandingCents",
                (SELECT coalesce(jsonb_agg(
                    jsonb_build_object('id',id,'name',name,'lastPaymentAt',last_payment) ||
                    CASE WHEN pending_override > 0 THEN jsonb_build_object('pendingOverrides',pending_override)
                         ELSE '{{}}'::jsonb END
                    ORDER BY lower(name),id), '[]') FROM results) AS items
        """, (q.strip(), q.strip(), unpaid_days, unpaid_days, pending_override, limit + 1, offset))
        row = cur.fetchone()
        return {**row, "items": row["items"][:limit], "hasMore": len(row["items"]) > limit}


@router.get("/fiado/customers/{customer_id}")
def customer_detail_route(customer_id: UUID, request: Request, ctx: SessionContext = Depends(require_owner)):
    return customer_detail(request, ctx.tenant_id, ctx.user_id, customer_id)


@router.patch("/fiado/customers/{customer_id}/contact")
def save_customer_contact(
    customer_id: UUID, body: CustomerContact, request: Request, ctx: SessionContext = Depends(require_owner),
):
    phone = re.sub(r"[ ().-]", "", body.phone.strip())
    if re.fullmatch(r"[0-9]{10}", phone):
        phone = "+52" + phone
    if phone and not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        raise HTTPException(422, "Escribe un número de 10 dígitos o incluye el prefijo internacional.")
    if body.remindersConsent and not phone:
        raise HTTPException(422, "Agrega un número para permitir recordatorios.")
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cur:
        _customer(cur, customer_id, for_update=True)
        cur.execute("UPDATE fiado_customers SET phone=%s, reminders_consent=%s WHERE id=%s",
                    (phone or None, body.remindersConsent, customer_id))
    return {"phone": phone or None, "remindersConsent": body.remindersConsent}


@router.post("/fiado/customers/{customer_id}/reminders")
def mark_fiado_reminder(
    customer_id: UUID, request: Request, key: UUID = Header(alias="Idempotency-Key"),
    ctx: SessionContext = Depends(require_owner),
):
    with _transaction(request, ctx.tenant_id, ctx.user_id) as cur:
        reminder_id = _lock_intent(cur, ctx.tenant_id, "fiado-reminder", key)
        customer = _customer(cur, customer_id, for_update=True)
        cur.execute("SELECT customer_id, sent_at FROM fiado_reminders WHERE id=%s", (reminder_id,))
        prior = cur.fetchone()
        if prior:
            if prior["customer_id"] != customer_id:
                raise HTTPException(409, "El intento guardado corresponde a otro cliente.")
            return {"sentAt": prior["sent_at"]}
        if not customer["reminders_consent"] or not customer["phone"] or _balance(cur, customer_id) <= 0:
            raise HTTPException(409, "Revisa el saldo y el permiso del cliente para recibir recordatorios.")
        cur.execute("""INSERT INTO fiado_reminders (id, tenant_id, customer_id, employee_id)
                       VALUES (%s,%s,%s,%s) RETURNING sent_at""",
                    (reminder_id, ctx.tenant_id, customer_id, ctx.user_id))
        return {"sentAt": cur.fetchone()["sent_at"]}


@router.post("/fiado/customers/{customer_id}/entries")
def add_fiado_entry_route(
    customer_id: UUID,
    request: Request,
    body: FiadoEntryCreate,
    key: UUID = Header(alias="Idempotency-Key"),
    ctx: SessionContext = Depends(require_owner),
):
    return add_fiado_entry(request, ctx.tenant_id, ctx.user_id, customer_id, body, key, owner_only=True)


class TaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    employeeId: UUID | None = None
    active: bool = True
    dueDate: date | None = None


TASK_FIELDS = """d.id,d.title,d.active,d.assigned_employee_id AS "employeeId",
    d.due_date AS "dueDate",d.completed_at AS "completedAt",d.completed_by AS "completedBy",
    CASE WHEN NOT d.active THEN 'archived'
         WHEN d.completed_at IS NOT NULL THEN 'completed'
         WHEN d.due_date < (now() AT TIME ZONE t.timezone)::date THEN 'overdue'
         ELSE 'open' END AS status"""


@router.get("/tasks")
def owner_tasks(request: Request, owner: SessionContext = Depends(require_owner),
                view: Literal["all", "open", "overdue", "completed", "archived"] = "all",
                limit: int = Query(default=200, ge=1, le=200),
                offset: int = Query(default=0, ge=0, le=PG_INT_MAX)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        cur.execute(f"""WITH tasks AS (
            SELECT {TASK_FIELDS} FROM day_tasks d JOIN tenants t ON t.id=d.tenant_id
        )
        SELECT status,count(*) AS total FROM tasks GROUP BY status""")
        counts = dict.fromkeys(("open", "overdue", "completed", "archived"), 0)
        counts.update({row["status"]: row["total"] for row in cur.fetchall()})
        cur.execute(f"""WITH tasks AS (
            SELECT {TASK_FIELDS},d.created_at FROM day_tasks d JOIN tenants t ON t.id=d.tenant_id
        ), members AS (
            SELECT user_id,name FROM public.list_tenant_members(%s)
        )
        SELECT tasks.*,assigned.name AS "employeeName",completed.name AS "completedByName"
        FROM tasks LEFT JOIN members assigned ON assigned.user_id=tasks."employeeId"
                   LEFT JOIN members completed ON completed.user_id=tasks."completedBy"
        WHERE %s='all' OR tasks.status=%s
        ORDER BY CASE tasks.status WHEN 'overdue' THEN 0 WHEN 'open' THEN 1 WHEN 'completed' THEN 2 ELSE 3 END,
                 CASE WHEN tasks.status IN ('open','overdue') THEN "dueDate" END NULLS LAST,
                 "completedAt" DESC NULLS LAST, created_at DESC, id
        LIMIT %s OFFSET %s""", (owner.tenant_id, view, view, limit+1, offset))
        rows = cur.fetchall()
        return {"items": rows[:limit], "counts": counts, "hasMore": len(rows) > limit}


def save_task(request, owner, task_id, body, *, create=False):
    title = body.title.strip()
    if not title:
        raise HTTPException(422, "Escribe el título de la tarea.")
    with _transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute("SELECT public.lock_till_actor(%s,%s,true) AS allowed", (owner.tenant_id, owner.user_id))
        if not cur.fetchone()["allowed"]:
            raise HTTPException(403, "No puedes administrar las tareas de este negocio.")
        due = body.dueDate
        current = None
        if not create:
            cur.execute("SELECT * FROM day_tasks WHERE id=%s FOR UPDATE", (task_id,))
            current = cur.fetchone()
            if current is None:
                raise HTTPException(404, "Tarea no encontrada.")
            if "dueDate" not in body.model_fields_set:
                due = current["due_date"]
            if current["completed_at"] is not None and (
                title, body.employeeId, due
            ) != (current["title"], current["assigned_employee_id"], current["due_date"]):
                raise HTTPException(409, "Una tarea completada conserva el título, la asignación y su fecha límite.")
        if body.employeeId is not None and (current is None or current["assigned_employee_id"] != body.employeeId):
            cur.execute(
                """SELECT 1 FROM public.list_tenant_members(%s)
                   WHERE user_id=%s AND role='employee' AND active""", (owner.tenant_id, body.employeeId),
            )
            if cur.fetchone() is None:
                raise HTTPException(422, "Elige un empleado activo de la tienda.")
        if create:
            cur.execute(
                """INSERT INTO day_tasks (id,tenant_id,key,title,assigned_employee_id,active,due_date)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
                (task_id, owner.tenant_id, str(task_id), title, body.employeeId, body.active, due),
            )
        else:
            cur.execute(
                "UPDATE day_tasks SET title=%s, assigned_employee_id=%s, active=%s, due_date=%s WHERE id=%s",
                (title, body.employeeId, body.active, due, task_id),
            )
        cur.execute(f"SELECT {TASK_FIELDS} FROM day_tasks d JOIN tenants t ON t.id=d.tenant_id WHERE d.id=%s",
                    (task_id,))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "Tarea no encontrada.")
        return row


@router.post("/tasks")
def create_task(request: Request, body: TaskInput, key: UUID = Header(alias="Idempotency-Key"),
                owner: SessionContext = Depends(require_owner)):
    return save_task(request, owner, uuid5(UUID(owner.tenant_id), f"task:{key}"), body, create=True)


@router.patch("/tasks/{task_id}")
def edit_task(request: Request, task_id: UUID, body: TaskInput,
              owner: SessionContext = Depends(require_owner)):
    return save_task(request, owner, task_id, body)


class SupportInput(BaseModel):
    saleId: UUID
    note: str = Field(min_length=1, max_length=1000)


class ResolutionInput(BaseModel):
    resolution: str = Field(min_length=1, max_length=1000)


def _pending_receipts(cur, limit: int, offset: int):
    cur.execute("""SELECT r.id, r.purchase_order_id AS "orderId", r.shipment_ref AS "shipmentRef",
                          r.status, r.created_at AS "createdAt", o.supplier_name AS supplier,
                          count(*) OVER () AS count
                   FROM receipts r JOIN purchase_orders o
                     ON (o.tenant_id, o.id) = (r.tenant_id, r.purchase_order_id)
                   WHERE r.status = 'awaiting_approval'
                   ORDER BY r.created_at, r.id LIMIT %s OFFSET %s""", (limit, offset))
    return cur.fetchall()


@router.get("/attention")
def owner_attention(request: Request, owner: SessionContext = Depends(require_owner)):
    def group(rows):
        count = rows[0]["count"] if rows else 0
        return {"count": count, "items": [{key: value for key, value in row.items() if key != "count"} for row in rows]}

    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        queues = {}
        for name, review in (("codiReview", True), ("codiPending", False)):
            cur.execute("""SELECT id, status, created_at AS "createdAt", charged_cents AS "chargedCents",
                                  count(*) OVER () AS count
                           FROM sales WHERE payment_method = 'pey' AND (
                               (%s AND status = 'por_conciliar') OR
                               (NOT %s AND status IN ('pending', 'creating_qr') AND expires_at > now())
                           )
                           ORDER BY created_at, id LIMIT 5""", (review, review))
            queues[name] = group(cur.fetchall())
        if request.app.state.inventory_receiving:
            queues["receipts"] = group(_pending_receipts(cur, 5, 0))
        return queues


_REPORT_ROWS = """
WITH movements AS (
    SELECT id, id AS sale_id, tenant_id, employee_id,
           coalesce(paid_at, occurred_at, created_at) AS occurred_at,
           CASE WHEN status = 'paid_cash' THEN 'cash' ELSE 'codi' END AS kind,
           charged_cents AS cents
    FROM sales WHERE status IN ('paid_cash', 'paid_pey')
      AND coalesce(paid_at, occurred_at, created_at) >= %(start)s
      AND coalesce(paid_at, occurred_at, created_at) < %(stop)s
    UNION ALL
    SELECT id, sale_id, tenant_id, employee_id, created_at, kind, amount_cents
    FROM fiado_entries WHERE created_at >= %(start)s AND created_at < %(stop)s
), filtered AS (
    SELECT * FROM movements
    WHERE (%(kinds)s::text[] IS NULL OR kind = ANY(%(kinds)s))
      AND (%(employee)s::uuid IS NULL OR employee_id = %(employee)s)
)
"""
_REPORT_LABELS = {"cash": "Efectivo", "codi": "CoDi confirmado", "charge": "Fiado generado", "payment": "Abonos a fiado"}


def _spreadsheet_cell(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


def report_calendar(cur, tenant):
    cur.execute("SELECT timezone FROM tenants WHERE id=%s", (tenant,))
    try:
        zone = ZoneInfo(cur.fetchone()["timezone"])
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo("America/Mexico_City")
    return zone, datetime.now(zone).date()


def report_period(start, end, zone):
    if start > end or (end - start).days > 30 or end == date.max:
        raise HTTPException(422, "Selecciona un periodo de hasta 31 días.")
    return datetime.combine(start, time.min, zone), datetime.combine(end + timedelta(days=1), time.min, zone)


@router.get("/closing-report")
def closing_report(
    request: Request, owner: SessionContext = Depends(require_export_owner),
    start: date | None = None, end: date | None = None, employee: UUID | None = None,
    method: Literal["cash", "codi", "fiado"] | None = None,
    output: Literal["json", "csv"] = "json",
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        zone, today = report_calendar(cur, owner.tenant_id)
        start, end = start or today, end or today
        first, stop = report_period(start, end, zone)
        kinds = ["charge", "payment"] if method == "fiado" else [method] if method else None
        query = {"start": first, "stop": stop,
                 "kinds": kinds, "employee": employee}
        cur.execute(_REPORT_ROWS + "SELECT kind, count(*) AS count, sum(cents) AS total FROM filtered GROUP BY kind", query)
        summary = {row["kind"]: row for row in cur.fetchall()}
        totals = {kind: summary.get(kind, {}).get("total", 0) for kind in _REPORT_LABELS}
        count = sum(group["count"] for group in summary.values())
        if output == "csv" and count > 10000:
            raise HTTPException(422, "Elige un periodo más corto para exportar hasta 10,000 movimientos.")
        query.update(limit=10000 if output == "csv" else limit, offset=0 if output == "csv" else offset)
        cur.execute(_REPORT_ROWS + """
            SELECT id, sale_id AS "saleId", kind, cents, occurred_at AS "occurredAt",
                   inventory_actor_name(tenant_id, employee_id) AS employee
            FROM filtered ORDER BY occurred_at DESC, id DESC, kind LIMIT %(limit)s OFFSET %(offset)s
        """, query)
        rows = cur.fetchall()
    if output == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Concepto", "Folio", "Fecha local", "Empleado", "Importe en centavos MXN"])
        for row in rows:
            writer.writerow([_REPORT_LABELS[row["kind"]], row["saleId"] or "",
                             row["occurredAt"].astimezone(zone).isoformat(),
                             _spreadsheet_cell(row["employee"]), row["cents"]])
        writer.writerow([])
        for kind, total in totals.items():
            writer.writerow(["Total " + _REPORT_LABELS[kind], "", "", "", total])
        return Response("\ufeff" + buffer.getvalue(), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="cierre-{start}-{end}.csv"',
            "Cache-Control": "no-store",
        })
    config = request.app.state.codi_active.get(UUID(owner.tenant_id))
    return {"items": rows, "totals": totals, "count": count, "hasMore": offset + limit < count,
            "start": start, "end": end, "timezone": zone.key,
            "receivingAccountLabel": getattr(config, "receiving_account_label", None)}


@router.get("/purchases/pending-receipts")
def owner_pending_receipts(
    request: Request, owner: SessionContext = Depends(require_owner),
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
):
    if not request.app.state.inventory_receiving:
        raise HTTPException(404, "Recepción aún no está habilitada.")
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        rows = _pending_receipts(cur, limit + 1, offset)
        return {"items": [{key: value for key, value in row.items() if key != "count"} for row in rows[:limit]],
                "hasMore": len(rows) > limit}


@router.get("/support/tickets")
def support_list(request: Request, owner: SessionContext = Depends(require_owner)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        cur.execute("""SELECT id,sale_id AS "saleId",note,status,resolution,
                              created_at AS "createdAt",resolved_at AS "resolvedAt"
                       FROM support_tickets ORDER BY created_at DESC,id DESC LIMIT 100""")
        return {"items": cur.fetchall()}


@router.post("/support/tickets")
def support_open(request: Request, body: SupportInput, key: UUID = Header(alias="Idempotency-Key"),
                 owner: SessionContext = Depends(require_owner)):
    note = body.note.strip()
    if not note:
        raise HTTPException(422, "Describe lo que necesitas revisar.")
    with _transaction(request, owner.tenant_id, owner.user_id) as cur:
        ticket = _lock_intent(cur, owner.tenant_id, "support", key)
        cur.execute("SELECT sale_id,note FROM support_tickets WHERE id=%s", (ticket,))
        prior = cur.fetchone()
        if prior:
            if prior["sale_id"] != body.saleId or prior["note"] != note:
                raise HTTPException(409, "La clave corresponde a otro ticket.")
            return {"id": ticket}
        cur.execute("SELECT 1 FROM sales WHERE id=%s", (body.saleId,))
        if cur.fetchone() is None:
            raise HTTPException(404, "Venta no encontrada.")
        cur.execute("""INSERT INTO support_tickets (id,tenant_id,sale_id,note,opened_by)
                       VALUES (%s,%s,%s,%s,%s)""", (ticket, owner.tenant_id, body.saleId, note, owner.user_id))
        return {"id": ticket}


@router.post("/support/tickets/{ticket_id}/resolve")
def support_resolve(request: Request, ticket_id: UUID, body: ResolutionInput,
                    owner: SessionContext = Depends(require_owner)):
    resolution = body.resolution.strip()
    if not resolution:
        raise HTTPException(422, "Escribe cómo se resolvió el ticket.")
    with _transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute("""UPDATE support_tickets SET status='resolved',resolution=%s,resolved_by=%s,resolved_at=now()
                       WHERE id=%s AND status='open'""", (resolution, owner.user_id, ticket_id))
        cur.execute("SELECT status FROM support_tickets WHERE id=%s", (ticket_id,))
        if cur.fetchone() is None:
            raise HTTPException(404, "Ticket no encontrado.")
        return {"status": "resolved"}


@router.get("/support/sales/{sale_id}")
def support_sale(request: Request, sale_id: UUID, owner: SessionContext = Depends(require_owner)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        cur.execute("""SELECT id,status,payment_method AS "paymentMethod",charged_cents AS "chargedCents",
                              expires_at AS "expiresAt"
                       FROM sales WHERE id=%s""", (sale_id,))
        sale = cur.fetchone()
        if sale is None:
            raise HTTPException(404, "Venta no encontrada.")
        cur.execute("""SELECT source, amount_cents AS "amountCents", applied, received_at AS "receivedAt"
                       FROM payments WHERE sale_id=%s ORDER BY received_at DESC LIMIT 100""", (sale_id,))
        payments = cur.fetchall()
        cur.execute("""SELECT outcome,received_at AS "receivedAt" FROM webhook_events
                       WHERE sale_id=%s ORDER BY received_at DESC LIMIT 100""", (sale_id,))
        return {"sale": sale, "payments": payments, "webhooks": cur.fetchall()}


class SettingsInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    businessType: str = Field("", max_length=80)
    ownerName: str = Field("", max_length=120)


@router.get("/settings")
def owner_settings(request: Request, owner: SessionContext = Depends(require_owner)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        cur.execute("""SELECT s.name, t.timezone, coalesce(p.business_type,'') AS "businessType",
                              coalesce(p.owner_name,'') AS "ownerName"
                       FROM stores s JOIN tenants t ON t.id=s.tenant_id
                       LEFT JOIN store_settings p ON p.tenant_id=s.tenant_id""")
        profile = cur.fetchone()
        if profile is None:
            raise HTTPException(404, "Tienda no encontrada.")
        return {**profile, "codiConfigured": UUID(owner.tenant_id) in request.app.state.codi_active}


@router.patch("/settings")
def save_settings(request: Request, body: SettingsInput, owner: SessionContext = Depends(require_owner)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Escribe el nombre de la tienda.")
    with _transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute("UPDATE stores SET name=%s WHERE tenant_id=%s RETURNING id", (name, owner.tenant_id))
        store = cur.fetchone()
        if store is None:
            raise HTTPException(404, "Tienda no encontrada.")
        cur.execute("UPDATE tenants SET name=%s WHERE id=%s", (name, owner.tenant_id))
        cur.execute("""INSERT INTO store_settings (tenant_id,store_id,business_type,owner_name)
                       VALUES (%s,%s,%s,%s) ON CONFLICT (tenant_id) DO UPDATE
                       SET business_type=excluded.business_type,owner_name=excluded.owner_name""",
                    (owner.tenant_id, store["id"], body.businessType.strip(), body.ownerName.strip()))
    return owner_settings(request, owner)
