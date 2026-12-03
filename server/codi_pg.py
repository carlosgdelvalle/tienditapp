"""Tenant and credential scoped CoDi checkout for PostgreSQL demo stores."""

import json
from contextlib import contextmanager
from datetime import timedelta
from dataclasses import dataclass, field
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .auth_routes import IdentityContext
from .business_pg import PG_INT_MAX, _require_mobile_cash_actor, _require_mobile_sale_actor, _sale_dict, lock_commercial_tenant
from .db_pg import set_tenant_context
from .margin_cost_pg import snapshot_line_cost
from .parser import line_total_cents
from .payments import apply_payment_pg
from .pey import PeyClient, PeyError, PeyTimeout, payload_cents, verify_webhook

router = APIRouter()
BASE = "/api/owner/pos/{tenant_id}/codi"
# PEY requires at least 360 seconds for an expiring QR.
EXPIRATION_SECONDS = 360


@dataclass(frozen=True)
class CodiConfiguration:
    tenant: UUID
    id: UUID | None
    provider: PeyClient = field(repr=False)
    secret: str = field(repr=False)
    receiving_account_label: str | None = None


class Line(BaseModel):
    productId: UUID
    qtyMilli: int = Field(gt=0, le=PG_INT_MAX, strict=True)


class Charge(BaseModel):
    items: list[Line] = Field(min_length=1, max_length=100)
    expectedTotalCents: int = Field(gt=0, le=PG_INT_MAX, strict=True)


@contextmanager
def transaction(request, tenant, actor=None):
    with request.app.state.pool.connection() as conn:
        set_tenant_context(conn, tenant_id=str(tenant), user_id=actor or "")
        with conn.cursor(row_factory=dict_row) as cursor:
            yield cursor


def configured(request, tenant):
    return tenant in request.app.state.codi_active


def read_sale(cur, sale_id, actor):
    cur.execute(
        "SELECT * FROM sales WHERE id = %s AND employee_id = %s AND payment_method = 'pey'",
        (sale_id, actor),
    )
    sale = cur.fetchone()
    if sale is None:
        raise HTTPException(404, "Cobro CoDi no encontrado.")
    return sale


def serialize(cur, sale):
    cur.execute("SELECT * FROM sale_items WHERE sale_id = %s ORDER BY id", (sale["id"],))
    return {**_sale_dict(sale, cur.fetchall()), "qrImage": sale["pey_qr_image"] if sale["status"] == "pending" else "",
            "demoMode": True}


def qr_fields(payload):
    containers = [payload] + [payload[key] for key in ("data", "qr") if isinstance(payload.get(key), dict)]
    qr_id = next((row[key] for row in containers for key in ("id", "qrId", "codiQrId", "qr_id") if row.get(key)), None)
    image = next((row[key] for row in containers for key in ("image", "qrImage", "imageUrl", "qr_image") if row.get(key)), "")
    if not isinstance(qr_id, str) or not qr_id or len(qr_id) > 120:
        raise ValueError("Missing QR reference")
    if not isinstance(image, str) or not 0 < len(image) <= 1_000_000:
        image = ""
    if image and not image.startswith("data:"):
        image = "data:image/png;base64," + image
    return qr_id, image


@router.get(BASE)
def availability(request: Request, tenant_id: UUID, actor: IdentityContext = Depends(_require_mobile_cash_actor)):
    return {"available": configured(request, tenant_id), "demoMode": True}


@router.post(BASE)
def create_charge(
    request: Request, tenant_id: UUID, body: Charge,
    key: UUID = Header(alias="Idempotency-Key"), actor: IdentityContext = Depends(_require_mobile_sale_actor),
):
    if not configured(request, tenant_id):
        raise HTTPException(404, "CoDi no está disponible para esta tienda.")
    config = request.app.state.codi_active[tenant_id]
    user = actor.user.id
    sale_id = uuid5(tenant_id, f"codi:{user}:{key}")
    quantities = {}
    for item in body.items:
        quantities[str(item.productId)] = quantities.get(str(item.productId), 0) + item.qtyMilli
    if max(quantities.values()) > PG_INT_MAX:
        raise HTTPException(422, "Cantidad fuera de rango.")
    intent = {"items": quantities, "expectedTotalCents": body.expectedTotalCents}
    with transaction(request, tenant_id, user) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"codi:{tenant_id}:{user}",))
        tenant_status = lock_commercial_tenant(cur, str(tenant_id), require_active=False)
        cur.execute(
            "SELECT 1 FROM memberships WHERE tenant_id = %s AND user_id = %s AND active AND can_sell",
            (tenant_id, user),
        )
        if cur.fetchone() is None:
            raise HTTPException(403, "Tu perfil no puede cobrar.")
        cur.execute("SELECT * FROM sales WHERE id = %s", (sale_id,))
        prior = cur.fetchone()
        if prior:
            if str(prior["employee_id"]) != user or prior["pey_intent"] != intent:
                raise HTTPException(409, "La clave corresponde a otro cobro.")
            return serialize(cur, prior)
        if tenant_status != "active":
            raise HTTPException(403, "El negocio no está habilitado para operar.")
        cur.execute(
            """SELECT 1 FROM sales WHERE employee_id = %s AND payment_method = 'pey'
               AND status IN ('creating_qr','por_conciliar','pending')""",
            (user,),
        )
        if cur.fetchone():
            raise HTTPException(409, "Consulta el cobro CoDi anterior antes de generar otro.")
        cur.execute("SELECT id FROM stores WHERE tenant_id = %s", (tenant_id,))
        store = cur.fetchone()
        if not store:
            raise HTTPException(404, "Tienda no encontrada.")
        lines = []
        for product_id, quantity in sorted(quantities.items()):
            cur.execute("SELECT * FROM products WHERE id = %s FOR SHARE", (product_id,))
            product = cur.fetchone()
            if product is None:
                raise HTTPException(404, "Producto no encontrado.")
            if product["kind"] == "producto" and not product["unlimited_stock"] and quantity > product["stock_milli"]:
                raise HTTPException(409, "Inventario insuficiente")
            if product["unit"] == "pieza" and quantity % 1000:
                raise HTTPException(422, "Ingresa piezas completas.")
            lines.append((product, quantity, line_total_cents(product["price_cents"], quantity)))
        total = sum(line[2] for line in lines)
        if total != body.expectedTotalCents:
            raise HTTPException(409, "El precio cambió. Actualiza el catálogo antes de cobrar.")
        cur.execute(
            """INSERT INTO sales (id, tenant_id, store_id, employee_id, status, payment_method,
                                  total_cents, charged_cents, pey_configuration_id, pey_intent, expires_at, codi_provenance)
               VALUES (%s, %s, %s, %s, 'creating_qr', 'pey', %s, 1, %s, %s, now() + %s * interval '1 second', 'demo')""",
            (sale_id, tenant_id, store["id"], user, total, config.id, Jsonb(intent), EXPIRATION_SECONDS),
        )
        for product, quantity, value in lines:
            cur.execute(
                """INSERT INTO sale_items (tenant_id, sale_id, product_id, name, unit, qty_milli,
                                           unit_price_cents, line_total_cents)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (tenant_id, sale_id, product["id"], product["name"], product["unit"], quantity,
                 product["price_cents"], value),
            )
            snapshot_line_cost(cur, tenant_id, cur.fetchone()["id"], product, quantity, product["unit"])

    qr_id, image = None, ""
    try:
        qr_id, image = qr_fields(config.provider.create_qr(
            amount_cents=1, concept=f"Abarpay {sale_id}", expiration_sec=EXPIRATION_SECONDS,
            sale_id=str(sale_id),
        ))
        status = "pending" if image else "por_conciliar"
    except PeyError as failure:
        # A transport/5xx response can leave an issued QR on the provider.
        status = "failed" if failure.status_code in {400, 401, 403, 404, 422} else "por_conciliar"
    except (PeyTimeout, ValueError):
        status = "por_conciliar"
    with transaction(request, tenant_id, user) as cur:
        cur.execute(
            """UPDATE sales SET status = %s, pey_qr_id = %s, pey_qr_image = %s,
                               pey_qr_available_at = CASE WHEN %s THEN clock_timestamp() ELSE NULL END,
                               pey_last_failure_at = CASE WHEN %s THEN NULL ELSE clock_timestamp() END,
                               pey_last_success_at = CASE WHEN %s THEN clock_timestamp() ELSE NULL END,
                               expires_at = CASE WHEN %s::text IS NULL THEN expires_at ELSE now() + %s * interval '1 second' END
               WHERE id = %s AND status = 'creating_qr'""",
            (status, qr_id, image, qr_id is not None, bool(image), bool(image), qr_id, EXPIRATION_SECONDS, sale_id),
        )
        return serialize(cur, read_sale(cur, sale_id, user))


REVIEWABLE = {"pending", "expired", "por_conciliar"}
MANUAL_SECONDS = 30
RESERVATION_SECONDS = 45


def review_summary(sale, actor_type):
    eligible = bool(sale["pey_qr_id"] and sale["status"] in REVIEWABLE)
    now = sale["db_now"]
    dates = []
    if sale["pey_check_until"]:
        dates.append(sale["pey_check_until"])
    if actor_type == "owner":
        issued = sale["pey_qr_available_at"] or sale["created_at"]
        dates.append(issued + timedelta(seconds=60))
    if actor_type != "mobile" and sale["pey_manual_at"]:
        dates.append(sale["pey_manual_at"] + timedelta(seconds=MANUAL_SECONDS))
    if actor_type == "mobile" and sale.get("pey_last_checked_at"):
        dates.append(sale["pey_last_checked_at"] + timedelta(seconds=4))
    retry_at = max(dates, default=now)
    return {"status": sale["status"], "eligible": eligible,
            "retryAt": retry_at if eligible and retry_at > now else None,
            "lastSuccessfulCheckAt": sale["pey_lookup_success_at"]}


def _review_event(cur, tenant, sale, token, actor_type, actor, reason, outcome):
    cur.execute("""INSERT INTO pey_review_events(tenant_id,sale_id,attempt_id,actor_type,actor_id,reason,outcome)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (tenant,sale,token,actor_type,actor,reason,outcome))


def _review_sale(cur, sale_id, mobile_user=None):
    cur.execute("""SELECT *,clock_timestamp() AS db_now FROM sales
                   WHERE id=%s AND payment_method='pey' AND (%s::uuid IS NULL OR employee_id=%s)
                   FOR UPDATE""", (sale_id,mobile_user,mobile_user))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Cobro CoDi no encontrado.")
    return row


def review_payment(request, tenant, sale_id, actor_type, actor, reason=None):
    mobile = actor_type == "mobile"
    actor_scope = actor if actor_type in {"mobile","owner"} else ""
    token = uuid4()
    with transaction(request,tenant,actor_scope) as cur:
        sale = _review_sale(cur,sale_id,actor if mobile else None)
        if (mobile and sale["status"] == "creating_qr" and sale["expires_at"] is not None
                and sale["expires_at"] < sale["db_now"]):
            cur.execute("UPDATE sales SET status='por_conciliar' WHERE id=%s",(sale_id,))
            sale["status"] = "por_conciliar"
        summary = review_summary(sale,actor_type)
        if not summary["eligible"] or summary["retryAt"] is not None:
            outcome = ("confirmed" if sale["status"] == "paid_pey" else
                       "recently_checked" if summary["retryAt"] else "unavailable")
            if not mobile:
                _review_event(cur,tenant,sale_id,token,actor_type,actor,reason,"attempted")
                _review_event(cur,tenant,sale_id,token,actor_type,actor,reason,outcome)
            return {**summary,"outcome":outcome}
        cur.execute("""UPDATE sales SET pey_check_token=%s,pey_check_until=clock_timestamp()+%s*interval '1 second',
                       pey_last_checked_at=clock_timestamp(),
                       pey_manual_at=CASE WHEN %s THEN pey_manual_at ELSE clock_timestamp() END WHERE id=%s""",
                    (token,RESERVATION_SECONDS,mobile,sale_id))
        _review_event(cur,tenant,sale_id,token,actor_type,actor,reason,"attempted")

    config = request.app.state.codi_configurations.get(sale["pey_configuration_id"])
    candidates = []
    verified = False
    if config is not None and config.tenant == tenant:
        try:
            items = config.provider.qr_transactions(sale["pey_qr_id"])
            verified = True
            bank = sale["pey_bank_account_id"]
            for item in items:
                identifier = item.get("transactionId") or item.get("id")
                amount = payload_cents(item.get("amount"))
                if (isinstance(identifier,str) and 0 < len(identifier) <= 120 and amount is not None
                        and 0 < amount <= PG_INT_MAX and str(item.get("status") or "").lower() == "paid"
                        and (bank is None or item.get("bankAccountId",bank) == bank)):
                    candidates.append((identifier,amount))
        except (PeyError,PeyTimeout,ValueError):
            verified = False
    with transaction(request,tenant,actor_scope) as cur:
        current = _review_sale(cur,sale_id)
        if current["pey_check_token"] != token:
            outcome = "confirmed" if current["status"] == "paid_pey" else "recently_checked"
        else:
            if verified and current["status"] in REVIEWABLE:
                for identifier, amount in sorted(candidates,key=lambda row: row[1] != sale["charged_cents"]):
                    apply_payment_pg(cur,sale_id=sale_id,transaction_id=identifier,amount_cents=amount,
                                     source="reconcile")
                cur.execute("""UPDATE sales SET status='expired' WHERE id=%s AND status='pending'
                               AND expires_at<clock_timestamp()""",(sale_id,))
            cur.execute("""UPDATE sales SET pey_check_token=NULL,pey_check_until=NULL,
                           pey_last_success_at=CASE WHEN %s THEN clock_timestamp() ELSE pey_last_success_at END,
                           pey_lookup_success_at=CASE WHEN %s THEN clock_timestamp() ELSE pey_lookup_success_at END,
                           pey_last_failure_at=CASE WHEN %s THEN pey_last_failure_at ELSE clock_timestamp() END
                           WHERE id=%s""",(verified,verified,verified,sale_id))
            current = _review_sale(cur,sale_id)
            outcome = ("confirmed" if current["status"] == "paid_pey" else
                       "provider_unavailable" if not verified else
                       "discrepancy" if current["status"] == "por_conciliar" or candidates else "no_payment")
        _review_event(cur,tenant,sale_id,token,actor_type,actor,reason,outcome)
        return {**review_summary(current,actor_type),"outcome":outcome}


@router.get(BASE + "/{sale_id}")
def check_charge(request: Request, tenant_id: UUID, sale_id: UUID,
                 actor: IdentityContext = Depends(_require_mobile_sale_actor)):
    user = actor.user.id
    review_payment(request,tenant_id,sale_id,"mobile",user)
    with transaction(request,tenant_id,user) as cur:
        return serialize(cur,read_sale(cur,sale_id,user))


def process_webhook(request, config, webhook_id, qr, tx, amount, bank):
    tenant = config.tenant
    with transaction(request, tenant) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"pey-webhook:{webhook_id}",))
        cur.execute("SELECT outcome FROM webhook_events WHERE webhook_id = %s", (webhook_id,))
        if cur.fetchone():
            return {"ok": True, "outcome": "duplicate"}
        cur.execute(
            """SELECT id FROM sales WHERE pey_qr_id = %s AND payment_method = 'pey'
               AND pey_configuration_id IS NOT DISTINCT FROM %s::uuid
               AND (pey_bank_account_id IS NULL OR pey_bank_account_id = %s)""",
            (qr, config.id, bank),
        )
        sale = cur.fetchone()
        if sale is None:
            # The callback may beat the QR response. A retry must still be eligible.
            raise HTTPException(404, "QR no registrado.")
        outcome = apply_payment_pg(cur, sale_id=sale["id"], transaction_id=tx, amount_cents=amount, source="webhook")
        cur.execute("INSERT INTO webhook_events (tenant_id, webhook_id, outcome, sale_id) VALUES (%s, %s, %s, %s)",
                    (tenant, webhook_id, outcome, sale["id"]))
        return {"ok": True, "outcome": outcome}


@router.post("/webhooks/pey")
@router.post("/api/webhooks/pey", include_in_schema=False)
@router.post("/webhooks/pey/{config_id}")
async def webhook(request: Request, config_id: UUID | None = None):
    config = request.app.state.codi_configurations.get(config_id)
    if config is None:
        raise HTTPException(503, "CoDi no configurado.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 65536:
            raise HTTPException(413, "Evento demasiado grande.")
    raw = bytes(body)
    if not verify_webhook(request.headers, raw, config.secret):
        raise HTTPException(401, "Firma inválida.")
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Evento inválido.") from None
    if not isinstance(event, dict):
        raise HTTPException(400, "Evento inválido.")
    if (event.get("type") or event.get("event")) != "codi.qr.payment_received":
        return {"ok": True, "outcome": "ignored_event"}
    data = event["data"] if isinstance(event.get("data"), dict) else event
    qr, tx, bank = (data.get(key) for key in ("codiQrId", "transactionId", "bankAccountId"))
    amount = payload_cents(data.get("amount"))
    webhook_id = request.headers.get("webhook-id", "")
    if (not all(isinstance(v, str) and 0 < len(v) <= 120 for v in (qr, tx, webhook_id))
            or (bank is not None and (not isinstance(bank, str) or not 0 < len(bank) <= 120))
            or amount is None or not 0 < amount <= PG_INT_MAX):
        raise HTTPException(400, "Evento inválido.")
    return await run_in_threadpool(process_webhook, request, config, webhook_id, qr, tx, amount, bank)
