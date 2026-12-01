"""Tenant-scoped inventory operations for linked Android phones."""

import logging
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .auth_routes import IdentityContext, require_identity
from .business_pg import PG_INT_MAX, _aliases
from .db_pg import set_tenant_context
from .owner_phone import MobileIdentity
from .parser import normalize, parse_count

logger = logging.getLogger("abarpay.inventory")

router = APIRouter(prefix="/api/mobile/{tenant_id}/inventory/v2")
TRACKED = "p.kind = 'producto' AND NOT p.unlimited_stock"
REVIEW = """(p.stock_milli < 0 OR EXISTS (SELECT 1 FROM inventory_cases c
              WHERE c.product_id = p.id AND c.tenant_id = p.tenant_id AND c.resolved_at IS NULL))"""
STATUSES = {
    "out": "p.stock_milli = 0",
    "low": "p.stock_milli > 0 AND p.stock_milli <= p.low_stock_milli",
    "review": REVIEW,
}
ITEM = f"""p.*, ({TRACKED}) AS tracked, ({REVIEW}) AS needs_review,
           (SELECT max(m.created_at) FROM inventory_movements m
            WHERE m.tenant_id = p.tenant_id AND m.product_id = p.id) AS updated_at"""
FRACTIONAL = {"kg", "g", "litro"}


def mobile_actor(
    request: Request, ctx: IdentityContext = Depends(require_identity),
    expected_actor: UUID | None = Header(None, alias="X-Inventory-Actor"),
) -> IdentityContext:
    if not request.app.state.inventory_v2:
        raise HTTPException(404, "Inventario aún no está habilitado.")
    if not isinstance(ctx.token, MobileIdentity):
        raise HTTPException(403, "Entra desde tu celular vinculado.")
    if expected_actor is not None and str(expected_actor) != str(ctx.user.id):
        raise HTTPException(403, "Cambió la cuenta de inventario.")
    return ctx


@contextmanager
def inventory_transaction(request, tenant_id, ctx, *, write=False, owner=False):
    with request.app.state.pool.connection() as conn:
        if not write:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_tenant_context(conn, tenant_id=str(tenant_id), user_id=ctx.user.id)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT inventory_actor_role(%s, %s) AS role", (tenant_id, write))
            role = cur.fetchone()["role"]
            if role is None or (owner and role != "owner"):
                raise HTTPException(403, "Tu perfil no tiene permiso para esta acción.")
            yield cur, role


def timestamp(value):
    return value.timestamp() if value is not None else None


def product_data(row):
    return {
        "id": str(row["id"]), "name": row["name"], "unit": row["unit"],
        "category": row["category"], "priceCents": row["price_cents"], "aliases": _aliases(row["aliases"]),
        "stockMilli": row["stock_milli"], "minimumMilli": row["low_stock_milli"],
        "stockRevision": row["stock_revision"], "tracked": row["tracked"],
        "needsReview": row["needs_review"], "updatedAt": timestamp(row["updated_at"]),
    }


def product_row(cur, product_id, *, lock=False):
    cur.execute(f"SELECT {ITEM} FROM products p WHERE p.id = %s" + (" FOR UPDATE OF p" if lock else ""), (product_id,))
    row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Producto no encontrado.")
    return row


def validate_qty(quantity, product):
    if quantity % 1000 and product["unit"] not in FRACTIONAL:
        raise HTTPException(422, "Captura unidades enteras para este producto.")


@router.get("")
def directory(
    request: Request, tenant_id: UUID, q: str = Query("", max_length=160),
    category: str = Query("", max_length=160),
    status: Literal["all", "out", "low", "review"] = "all",
    limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    ctx: IdentityContext = Depends(mobile_actor),
):
    with inventory_transaction(request, tenant_id, ctx) as (cur, role):
        cur.execute(
            f"""SELECT count(*) FILTER (WHERE {STATUSES['out']}) AS out,
                       count(*) FILTER (WHERE {STATUSES['low']}) AS low,
                       count(*) FILTER (WHERE {REVIEW}) AS review
                FROM products p WHERE {TRACKED}"""
        )
        counts = cur.fetchone()
        cur.execute("SELECT DISTINCT category FROM products WHERE category IS NOT NULL AND category <> '' ORDER BY category")
        categories = [row["category"] for row in cur.fetchall()]
        conditions = ["true"]
        args = []
        if needle := normalize(q):
            conditions.append("""strpos(regexp_replace(lower(translate(p.name || ' ' || p.aliases,
                               'áéíóúüñÁÉÍÓÚÜÑ', 'aeiouunAEIOUUN')), '\\s+', ' ', 'g'), %s) > 0
                               OR EXISTS (SELECT 1 FROM barcodes b WHERE b.tenant_id = p.tenant_id
                                          AND b.product_id = p.id AND b.code = %s)""")
            args.extend([needle, q.strip()])
        if category:
            conditions.append("p.category = %s")
            args.append(category)
        if status != "all":
            conditions.extend([TRACKED, STATUSES[status]])
        predicate = " AND ".join(f"({condition})" for condition in conditions)
        cur.execute(f"SELECT count(*) AS total FROM products p WHERE {predicate}", args)
        total = cur.fetchone()["total"]
        cur.execute(
            f"SELECT {ITEM} FROM products p WHERE {predicate} "
            "ORDER BY lower(p.name), p.id LIMIT %s OFFSET %s", [*args, limit, offset],
        )
        return {
            "items": [product_data(row) for row in cur.fetchall()], "counts": counts,
            "categories": categories, "total": total, "actorId": ctx.user.id, "role": role,
            "receiving": request.app.state.inventory_receiving,
        }


@router.get("/barcode")
def barcode(request: Request, tenant_id: UUID, code: str = Query(min_length=1, max_length=128),
            ctx: IdentityContext = Depends(mobile_actor)):
    with inventory_transaction(request, tenant_id, ctx) as (cur, _):
        cur.execute("SELECT product_id FROM barcodes WHERE code = %s", (code.strip(),))
        barcode_row = cur.fetchone()
        if barcode_row is None:
            raise HTTPException(404, "No encontramos ese código.")
        return product_data(product_row(cur, barcode_row["product_id"]))


@router.get("/products/{product_id}")
def detail(request: Request, tenant_id: UUID, product_id: UUID,
           ctx: IdentityContext = Depends(mobile_actor)):
    with inventory_transaction(request, tenant_id, ctx) as (cur, _):
        product = product_data(product_row(cur, product_id))
        cur.execute(
            """SELECT c.*, m.sale_id, inventory_actor_name(c.tenant_id, c.resolved_by) AS resolver
               FROM inventory_cases c LEFT JOIN inventory_movements m
               ON (c.tenant_id, c.movement_id) = (m.tenant_id, m.id)
               WHERE c.product_id = %s
               ORDER BY c.resolved_at NULLS FIRST, c.created_at DESC, c.id DESC LIMIT 100""",
            (product_id,),
        )
        product["cases"] = [
            {"id": str(row["id"]), "observedMilli": row["observed_milli"],
             "movementId": str(row["movement_id"]) if row["movement_id"] else None,
             "saleId": str(row["sale_id"]) if row["sale_id"] else None,
             "createdAt": timestamp(row["created_at"]), "resolvedAt": timestamp(row["resolved_at"]),
             "resolver": row["resolver"], "resolutionReason": row["resolution_reason"],
             "resolutionMovementId": str(row["resolution_movement_id"]) if row["resolution_movement_id"] else None}
            for row in cur.fetchall()
        ]
        return product


@router.get("/products/{product_id}/history")
def history(
    request: Request, tenant_id: UUID, product_id: UUID, offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100), ctx: IdentityContext = Depends(mobile_actor),
):
    with inventory_transaction(request, tenant_id, ctx) as (cur, _):
        product_row(cur, product_id)
        cur.execute(
            """SELECT m.*, inventory_actor_name(m.tenant_id, m.employee_id) AS actor
               FROM inventory_movements m WHERE m.product_id = %s
               ORDER BY m.created_at DESC, m.id DESC LIMIT %s OFFSET %s""",
            (product_id, limit + 1, offset),
        )
        rows = cur.fetchall()
        return {
            "items": [
                {"id": str(row["id"]), "deltaMilli": row["delta_milli"], "reason": row["reason"],
                 "actor": row["actor"], "actorId": str(row["employee_id"]) if row["employee_id"] else None,
                 "createdAt": timestamp(row["created_at"]),
                 "saleId": str(row["sale_id"]) if row["sale_id"] else None,
                 "receiptId": str(row["receipt_id"]) if row.get("receipt_id") else None}
                for row in rows[:limit]
            ],
            "hasMore": len(rows) > limit,
        }


def run_intent(cur, tenant_id, actor, key, payload, apply):
    # Same key is serialized even if the caller changes the target product.
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"inventory:{tenant_id}:{key}",))
    cur.execute("SELECT actor_id, payload, status, result FROM inventory_intents WHERE id = %s", (key,))
    previous = cur.fetchone()
    if previous:
        if str(previous["actor_id"]) != str(actor) or previous["payload"] != payload:
            return JSONResponse({"code": "IDEMPOTENCY_MISMATCH", "message": "La clave pertenece a otra operación."}, 409)
        logger.info("inventory replay action=%s status=%s", payload["action"], previous["status"])
        return JSONResponse(previous["result"], previous["status"])
    status, result = apply()
    cur.execute(
        """INSERT INTO inventory_intents (tenant_id, id, actor_id, payload, status, result)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (tenant_id, key, actor, Jsonb(payload), status, Jsonb(result)),
    )
    logger.info("inventory outcome action=%s status=%s code=%s", payload["action"], status, result.get("code", result.get("status")))
    return JSONResponse(result, status)


class Operation(BaseModel, extra="forbid"):
    kind: Literal["count", "entry", "exit"]
    quantityMilli: int = Field(ge=0, le=PG_INT_MAX, strict=True)
    expectedRevision: int | None = Field(None, ge=0, le=2**63 - 1, strict=True)
    reason: str = Field("", max_length=180)
    unit: str | None = Field(None, max_length=32)


@router.post("/products/{product_id}/operations")
def operation(
    request: Request, tenant_id: UUID, product_id: UUID, body: Operation,
    key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(mobile_actor),
):
    reason = body.reason.strip()
    if body.kind == "count" and body.expectedRevision is None:
        raise HTTPException(422, "Falta la revisión del conteo.")
    if body.kind != "count" and (body.quantityMilli == 0 or not reason or body.expectedRevision is not None):
        raise HTTPException(422, "Captura una cantidad positiva y un motivo.")
    with inventory_transaction(request, tenant_id, ctx, write=True) as (cur, _):
        def apply():
            p = product_row(cur, product_id, lock=True)
            if body.kind == "count" and p["stock_revision"] != body.expectedRevision:
                cur.execute(
                    """INSERT INTO inventory_cases
                       (tenant_id, product_id, operation_id, observed_milli, expected_revision, actor_id)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                    (tenant_id, product_id, key, body.quantityMilli, body.expectedRevision, ctx.user.id),
                )
                return 409, {"code": "STALE_STOCK", "caseId": str(cur.fetchone()["id"]),
                             "stockMilli": p["stock_milli"], "stockRevision": p["stock_revision"]}
            if not p["tracked"]:
                raise HTTPException(409, "Este producto no lleva inventario.")
            if body.unit is not None and body.unit != p["unit"]:
                return 409, {"code": "UNIT_CHANGED", "message": "La unidad del producto cambió.",
                             "stockMilli": p["stock_milli"], "stockRevision": p["stock_revision"]}
            validate_qty(body.quantityMilli, p)
            before = p["stock_milli"]
            if body.kind == "count":
                after = body.quantityMilli
            else:
                after = before + body.quantityMilli * (1 if body.kind == "entry" else -1)
            if body.kind == "exit" and after < 0:
                return 409, {"code": "INSUFFICIENT_STOCK", "stockMilli": before, "stockRevision": p["stock_revision"]}
            if after > PG_INT_MAX or abs(after - before) > PG_INT_MAX:
                raise HTTPException(422, "La cantidad supera el máximo permitido.")
            cur.execute("UPDATE products SET stock_milli = %s WHERE id = %s RETURNING stock_revision", (after, product_id))
            revision = cur.fetchone()["stock_revision"]
            label = {"count": "Conteo", "entry": "Entrada", "exit": "Salida"}[body.kind]
            cur.execute(
                """INSERT INTO inventory_movements (tenant_id, product_id, delta_milli, reason, employee_id)
                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                (tenant_id, product_id, after - before, f"{label}: {reason}" if reason else label, ctx.user.id),
            )
            return 200, {"code": "SAVED", "stockMilli": after, "stockRevision": revision,
                         "movementId": str(cur.fetchone()["id"])}

        return run_intent(cur, tenant_id, ctx.user.id, key, {
            **body.model_dump(exclude={"unit"} if body.unit is None else set()),
            "productId": str(product_id), "reason": reason, "action": "operation",
        }, apply)


class Minimum(BaseModel):
    minimumMilli: int = Field(ge=0, le=PG_INT_MAX, strict=True)


@router.post("/products/{product_id}/minimum")
def minimum(request: Request, tenant_id: UUID, product_id: UUID, body: Minimum,
            ctx: IdentityContext = Depends(mobile_actor)):
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        p = product_row(cur, product_id, lock=True)
        if not p["tracked"]:
            raise HTTPException(409, "Este producto no lleva inventario.")
        validate_qty(body.minimumMilli, p)
        cur.execute("UPDATE products SET low_stock_milli = %s WHERE id = %s", (body.minimumMilli, product_id))
        return {"minimumMilli": body.minimumMilli}


class Resolution(BaseModel):
    reason: str = Field(min_length=1, max_length=180)
    movementId: UUID | None = None


@router.post("/cases/{case_id}/resolve")
def resolve(request: Request, tenant_id: UUID, case_id: UUID, body: Resolution,
            key: UUID = Header(alias="Idempotency-Key"), ctx: IdentityContext = Depends(mobile_actor)):
    if not (reason := body.reason.strip()):
        raise HTTPException(422, "Escribe un motivo.")
    with inventory_transaction(request, tenant_id, ctx, write=True, owner=True) as (cur, _):
        def apply():
            cur.execute("SELECT * FROM inventory_cases WHERE id = %s FOR UPDATE", (case_id,))
            case = cur.fetchone()
            if not case:
                raise HTTPException(404, "Diferencia no encontrada.")
            if case["resolved_at"]:
                raise HTTPException(409, "La diferencia ya fue revisada.")
            if body.movementId:
                cur.execute(
                    """SELECT 1 FROM inventory_movements
                       WHERE id = %s AND product_id = %s AND created_at >= %s
                         AND (reason = 'Conteo' OR reason LIKE 'Conteo: %%')""",
                    (body.movementId, case["product_id"], case["created_at"]),
                )
                if not cur.fetchone():
                    raise HTTPException(422, "Elige un conteo posterior de este producto.")
            cur.execute(
                """UPDATE inventory_cases SET resolved_at = now(), resolved_by = %s,
                   resolution_reason = %s, resolution_movement_id = %s WHERE id = %s""",
                (ctx.user.id, reason, body.movementId, case_id),
            )
            return 200, {"code": "RESOLVED", "caseId": str(case_id)}
        return run_intent(cur, tenant_id, ctx.user.id, key, {
            "action": "resolve", "caseId": str(case_id), "reason": reason,
            "movementId": str(body.movementId) if body.movementId else None,
        }, apply)


class VoiceCount(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/voice")
def voice(request: Request, tenant_id: UUID, body: VoiceCount,
          ctx: IdentityContext = Depends(mobile_actor)):
    with inventory_transaction(request, tenant_id, ctx) as (cur, _):
        cur.execute(f"SELECT id, name, aliases, unit FROM products p WHERE {TRACKED}")
        return parse_count(body.text, cur.fetchall(), strict=True)
