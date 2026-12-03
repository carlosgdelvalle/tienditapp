"""PostgreSQL drawer handover. Checkout continues to use the sales ledger."""

from contextlib import contextmanager
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .auth_routes import IdentityContext, SessionContext, require_owner
from .business_pg import PG_INT_MAX, _require_mobile_cash_actor
from .db_pg import set_tenant_context
from .identity import sha256_hex

router = APIRouter(prefix="/api")


class Opening(BaseModel):
    openingFloatCents: int = Field(ge=0, le=PG_INT_MAX)


class Movement(BaseModel):
    direction: Literal["in", "out"]
    tender: Literal["cash", "transfer", "other"]
    amountCents: int = Field(gt=0, le=PG_INT_MAX)
    reason: str = Field(min_length=1, max_length=200)


class Count(BaseModel):
    countedCents: int = Field(ge=0, le=PG_INT_MAX)


class Review(BaseModel):
    decision: Literal["accepted", "observed"]
    reason: str = Field(min_length=1, max_length=300)
    lateCount: int = Field(ge=0)


def lock_drawer(cur, tenant):
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"till:{tenant}",))


@contextmanager
def transaction(request, tenant, actor, *, write=False, owner=False):
    with request.app.state.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        set_tenant_context(conn, tenant_id=str(tenant), user_id=actor)
        if write:
            lock_drawer(cur, tenant)
            cur.execute("SELECT public.lock_till_actor(%s,%s,%s) AS allowed", (tenant, actor, owner))
            if not cur.fetchone()["allowed"]:
                raise HTTPException(403, "Tu permiso de caja cambió.")
        yield cur


def apply_intent(cur, tenant, key, *, intent, perform):
    fingerprint = sha256_hex(json.dumps(intent, sort_keys=True, separators=(",", ":")))
    cur.execute("SELECT fingerprint,outcome FROM till_intents WHERE tenant_id=%s AND key=%s", (tenant, key))
    receipt = cur.fetchone()
    if receipt is not None:
        if receipt["fingerprint"] != fingerprint:
            raise HTTPException(409, "Esta confirmación pertenece a otro registro de caja.")
        return receipt["outcome"]
    result = jsonable_encoder(perform())
    cur.execute("INSERT INTO till_intents (tenant_id,key,fingerprint,outcome) VALUES (%s,%s,%s,%s)",
                (tenant, key, fingerprint, Jsonb(result)))
    return result


def reason_text(reason):
    if not reason.strip():
        raise HTTPException(422, "Escribe el motivo.")
    return reason.strip()


def mobile_shift(row):
    if row is None:
        return None
    return {"id": row["id"], "status": row["status"], "openedAt": row["opened_at"],
            "closedAt": row["closed_at"], "deliveredAt": row["delivered_at"]}


def in_progress(cur):
    cur.execute("""SELECT * FROM till_shifts WHERE status IN ('open','counted')
                   ORDER BY opened_at DESC LIMIT 1""")
    return cur.fetchone()


def get_shift(cur, shift_id):
    cur.execute("SELECT * FROM till_shifts WHERE id=%s", (shift_id,))
    row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Turno no encontrado en este negocio.")
    return row


def require_state(row, state):
    if row["status"] != state:
        raise HTTPException(409, "El turno cambió. Actualiza la caja.")


def opened(cur, tenant, actor, body):
    if in_progress(cur):
        raise HTTPException(409, "Entrega el turno actual antes de abrir otro.")
    cur.execute("""INSERT INTO till_shifts (tenant_id,store_id,opened_by,opened_at,opening_float_cents)
                   SELECT %s,id,%s,clock_timestamp(),%s FROM stores WHERE tenant_id=%s RETURNING *""",
                (tenant, actor, body.openingFloatCents, tenant))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Negocio no encontrado.")
    return {"shift": mobile_shift(row)}


def moved(cur, tenant, actor, shift_id, body):
    require_state(get_shift(cur, shift_id), "open")
    cur.execute("""INSERT INTO till_movements (tenant_id,shift_id,actor_id,kind,tender,amount_cents,reason,occurred_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()) RETURNING id""",
                (tenant, shift_id, actor, body.direction, body.tender, body.amountCents, reason_text(body.reason)))
    return {"movementId": cur.fetchone()["id"]}


def counted(cur, actor, shift_id, body):
    row = get_shift(cur, shift_id)
    require_state(row, "open")
    cur.execute("""SELECT coalesce(sum(CASE WHEN kind='out' THEN -amount_cents ELSE amount_cents END),0) AS net
                   FROM till_movements WHERE shift_id=%s AND tender='cash' AND NOT after_count""", (shift_id,))
    expected = row["opening_float_cents"] + cur.fetchone()["net"]
    cur.execute("""UPDATE till_shifts SET status='counted',closed_by=%s,closed_at=clock_timestamp(),
                   counted_cents=%s,expected_cents=%s,variance_cents=%s WHERE id=%s RETURNING *""",
                (actor, body.countedCents, expected, body.countedCents - expected, shift_id))
    return {"shift": mobile_shift(cur.fetchone())}


def delivered(cur, actor, shift_id):
    require_state(get_shift(cur, shift_id), "counted")
    cur.execute("""UPDATE till_shifts SET status='delivered',delivered_by=%s,delivered_at=clock_timestamp()
                   WHERE id=%s RETURNING *""", (actor, shift_id))
    return {"shift": mobile_shift(cur.fetchone())}


@router.get("/mobile/{tenant_id}/till")
def mobile_current(tenant_id: UUID, request: Request, ctx: IdentityContext = Depends(_require_mobile_cash_actor)):
    with transaction(request, tenant_id, ctx.user.id) as cur:
        return {"shift": mobile_shift(in_progress(cur))}


def mobile_write(request, tenant_id, ctx, key, action, shift_id, body, perform):
    who = ctx.user.id
    with transaction(request, tenant_id, who, write=True) as cur:
        return apply_intent(cur, tenant_id, key,
                            intent=[who, action, str(shift_id), body.model_dump() if body else None],
                            perform=lambda: perform(cur))


@router.post("/mobile/{tenant_id}/till/open")
def open_shift(tenant_id: UUID, body: Opening, request: Request, key: UUID = Header(alias="Idempotency-Key"),
               ctx: IdentityContext = Depends(_require_mobile_cash_actor)):
    return mobile_write(request, tenant_id, ctx, key, "open", None, body,
                        lambda cur: opened(cur, tenant_id, ctx.user.id, body))


@router.post("/mobile/{tenant_id}/till/shifts/{shift_id}/movements")
def record_movement(tenant_id: UUID, shift_id: UUID, body: Movement, request: Request,
                    key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(_require_mobile_cash_actor)):
    return mobile_write(request, tenant_id, ctx, key, "movement", shift_id, body,
                        lambda cur: moved(cur, tenant_id, ctx.user.id, shift_id, body))


@router.post("/mobile/{tenant_id}/till/shifts/{shift_id}/count")
def count_shift(tenant_id: UUID, shift_id: UUID, body: Count, request: Request,
                key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(_require_mobile_cash_actor)):
    return mobile_write(request, tenant_id, ctx, key, "count", shift_id, body,
                        lambda cur: counted(cur, ctx.user.id, shift_id, body))


@router.post("/mobile/{tenant_id}/till/shifts/{shift_id}/deliver")
def deliver_shift(tenant_id: UUID, shift_id: UUID, request: Request, key: UUID = Header(alias="Idempotency-Key"),
                  ctx: IdentityContext = Depends(_require_mobile_cash_actor)):
    return mobile_write(request, tenant_id, ctx, key, "deliver", shift_id, None,
                        lambda cur: delivered(cur, ctx.user.id, shift_id))


_OWNER_SHIFTS = """
SELECT s.id,s.status,s.opened_at AS "openedAt",s.closed_at AS "countedAt",
    s.delivered_at AS "deliveredAt",s.reviewed_at AS "reviewedAt",s.review_reason AS "reviewReason",
    s.opening_float_cents AS "openingFloatCents",s.expected_cents AS "expectedCents",
    s.counted_cents AS "countedCents",s.variance_cents AS "varianceCents",
    s.opened_by AS "openedBy",s.closed_by AS "countedBy",
    s.delivered_by AS "deliveredBy",s.reviewed_by AS "reviewedBy",
    m.late_count AS "lateCount",m.late_cents AS "lateCents"
FROM till_shifts s CROSS JOIN LATERAL (
    SELECT count(*) AS late_count,coalesce(sum(amount_cents),0) AS late_cents
    FROM till_movements WHERE shift_id=s.id AND tenant_id=s.tenant_id AND after_count
) m
WHERE s.status IN ('delivered','accepted','observed')
"""


@router.get("/owner/till")
def owner_shifts(request: Request, offset: int = Query(0, ge=0), ctx: SessionContext = Depends(require_owner)):
    with transaction(request, ctx.tenant_id, ctx.user_id) as cur:
        cur.execute(_OWNER_SHIFTS + " ORDER BY s.delivered_at DESC NULLS LAST,s.id LIMIT 21 OFFSET %s", (offset,))
        rows = cur.fetchall()
        cur.execute("SELECT user_id,name FROM public.list_tenant_members(%s)", (ctx.tenant_id,))
        people = {str(r["user_id"]): r["name"] for r in cur.fetchall()}
        return {"items": rows[:20], "hasMore": len(rows) > 20, "people": people}


@router.get("/owner/till/shifts/{shift_id}/movements")
def owner_movements(shift_id: UUID, request: Request, late: bool = False, offset: int = Query(0, ge=0),
                    ctx: SessionContext = Depends(require_owner)):
    with transaction(request, ctx.tenant_id, ctx.user_id) as cur:
        shift = get_shift(cur, shift_id)
        if shift["status"] not in {"delivered", "accepted", "observed"}:
            raise HTTPException(409, "El turno aún no se entrega.")
        cur.execute("""SELECT id,kind,tender,amount_cents AS "amountCents",sale_id AS "saleId",
                              fiado_entry_id AS "fiadoEntryId",reason,
                       actor_id AS "actorId",occurred_at AS "occurredAt",recorded_at AS "recordedAt"
                       FROM till_movements WHERE shift_id=%s AND after_count=%s
                       ORDER BY recorded_at,id LIMIT 31 OFFSET %s""", (shift_id, late, offset))
        rows = cur.fetchall()
        return {"items": rows[:30], "hasMore": len(rows) > 30}


def review(cur, actor, shift_id, body):
    require_state(get_shift(cur, shift_id), "delivered")
    cur.execute("SELECT count(*) AS total FROM till_movements WHERE shift_id=%s AND after_count", (shift_id,))
    if body.lateCount != cur.fetchone()["total"]:
        raise HTTPException(409, "Llegaron ventas posteriores al conteo. Actualiza el turno antes de decidir.")
    cur.execute("""UPDATE till_shifts SET status=%s,reviewed_by=%s,reviewed_at=clock_timestamp(),review_reason=%s
                   WHERE id=%s RETURNING reviewed_at""",
                (body.decision, actor, reason_text(body.reason), shift_id))
    return {"id": shift_id, "status": body.decision, "reviewedAt": cur.fetchone()["reviewed_at"]}


@router.post("/owner/till/shifts/{shift_id}/review")
def review_shift(shift_id: UUID, body: Review, request: Request, key: UUID = Header(alias="Idempotency-Key"),
                 ctx: SessionContext = Depends(require_owner)):
    with transaction(request, ctx.tenant_id, ctx.user_id, write=True, owner=True) as cur:
        return apply_intent(cur, ctx.tenant_id, key, intent=[ctx.user_id, "review", str(shift_id), body.model_dump()],
                            perform=lambda: review(cur, ctx.user_id, shift_id, body))
