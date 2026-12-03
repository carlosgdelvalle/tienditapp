"""Shared, tenant-scoped PostgreSQL ticket workflow."""

from typing import Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, model_validator

from .auth_routes import SessionContext, require_owner
from .codi_pg import review_payment, review_summary
from .owner_operations_pg import _transaction

router = APIRouter(prefix="/api/owner/support")
Category = Literal["access", "payment", "inventory", "purchases"]
Severity = Literal["urgent", "high", "normal"]
QueueStatus = Literal["pending", "assigned", "resolved"]
AssigneeRoles = {"admin", "operations"}
_COLUMNS = """id,sale_id AS "saleId",note,subject,category,severity,status,version,
              assigned_staff_id AS "assigneeId",resolution,resolved_by,
              created_at AS "createdAt",resolved_at AS "resolvedAt" """


class OpenTicket(BaseModel):
    subject: str | None = Field(None, max_length=120)
    category: Category | None = None
    saleId: UUID | None = None
    note: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_ticket(self):
        if not self.note.strip():
            raise ValueError("Describe lo que necesitas revisar.")
        if self.subject is None and self.category is None and self.saleId:
            return self  # Existing folio-only clients
        if not self.subject or not self.subject.strip() or self.category is None:
            raise ValueError("Escribe el asunto y elige una categoría.")
        return self


class TicketAction(BaseModel):
    action: Literal["reply", "note", "assignment", "severity", "resolve", "reopen"]
    version: int = Field(ge=0)
    message: str | None = Field(None, max_length=1000)
    assigneeId: str | None = Field(None, max_length=100)
    severity: Severity | None = None


class LegacyResolution(BaseModel):
    resolution: str = Field(min_length=1, max_length=1000)


class AccessReason(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


def reason_text(value):
    value = (value or "").strip()
    if not value:
        raise HTTPException(422, "Escribe el motivo o mensaje.")
    return value


def ticket_record(row, *, staff=False):
    return {
        **{k: v for k, v in row.items() if k not in {"resolved_by", "assigneeId"}},
        "queueStatus": ("resolved" if row["status"] == "resolved" else "assigned" if row["assigneeId"] else "pending"),
        **({"assigneeId": row["assigneeId"]} if staff else {}),
    }


def load_ticket(cur, ticket, *, lock=False):
    cur.execute("SELECT " + _COLUMNS + " FROM support_tickets WHERE id=%s" + (" FOR UPDATE" if lock else ""),
                (ticket,))
    row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Ticket no encontrado.")
    return row


def event(cur, tenant, ticket, kind, actor_type, actor, message=None, *, at=None):
    cur.execute("""INSERT INTO support_ticket_events(tenant_id,ticket_id,kind,actor_type,actor_id,message,created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,coalesce(%s,clock_timestamp()))""",
                (tenant, ticket, kind, actor_type, actor, message, at))


def detail(cur, ticket, *, staff=False, after=0):
    row = load_ticket(cur, ticket)
    cur.execute("""SELECT id,kind,actor_type AS "actorType",message,created_at AS "createdAt"
                          """ + (',actor_id AS "actorId"' if staff else '') + """
                   FROM support_ticket_events WHERE ticket_id=%s AND id>%s
                     AND (%s OR kind IN ('reply','resolve','reopen')) ORDER BY id LIMIT 101""",
                (ticket, after, staff))
    events = cur.fetchall()
    prior = row["resolution"]
    if not after and prior and row["version"] == 0:
        events.insert(0, {"id": 0, "kind": "resolve", "actorType": "owner", "message": prior,
                          "createdAt": row["resolvedAt"]})
    return {**ticket_record(row, staff=staff), "events": events[:100], "hasMore": len(events) > 100}


def _intent(cur, tenant, actor_type, actor, key, payload):
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (f"support:{tenant}:{actor_type}:{actor}:{key}",))
    cur.execute("""SELECT payload,outcome FROM support_intents WHERE tenant_id=%s
                   AND actor_type=%s AND actor_id=%s AND request_key=%s""", (tenant, actor_type, actor, key))
    prior = cur.fetchone()
    if prior and prior["payload"] != payload:
        raise HTTPException(409, "La clave corresponde a otra acción.")
    return prior["outcome"] if prior else None


def _save_intent(cur, tenant, actor_type, actor, key, payload, result):
    cur.execute("""INSERT INTO support_intents(tenant_id,actor_type,actor_id,request_key,payload,outcome)
                   VALUES (%s,%s,%s,%s,%s,%s)""", (tenant, actor_type, actor, key, Jsonb(payload), Jsonb(result)))
    return result


def change_ticket(request, tenant, actor, actor_type, ticket, action, key, *, legacy=False):
    if actor_type == "owner" and action.action not in {"reply", "resolve", "reopen"}:
        raise HTTPException(403, "No puedes realizar esta acción.")
    payload = {"ticket": str(ticket), **action.model_dump(mode="json")}
    with _transaction(request, str(tenant), actor if actor_type == "owner" else "") as cur:
        prior = _intent(cur, tenant, actor_type, actor, key, payload)
        if prior is not None:
            return prior
        row = load_ticket(cur, ticket, lock=True)
        if not legacy and row["version"] != action.version:
            raise HTTPException(409, "El ticket cambió. Actualiza e intenta de nuevo.")
        if legacy and row["status"] == "resolved":
            return _save_intent(cur, tenant, actor_type, actor, key, payload,
                                {"status": "resolved", "version": row["version"]})
        if action.action != "reopen" and row["status"] != "open":
            raise HTTPException(409, "Reabre el ticket antes de actualizarlo.")
        if action.action == "reopen" and row["status"] != "resolved":
            raise HTTPException(409, "El ticket ya está abierto.")

        note = reason_text(action.message) if action.action != "assignment" else None
        status, assigned, severity = row["status"], row["assigneeId"], row["severity"]
        store = request.app.state.platform_auth
        if action.action == "assignment":
            if action.assigneeId and not eligible_staff(store, action.assigneeId):
                raise HTTPException(422, "Elige una cuenta activa de Operaciones o Administración.")
            assigned = action.assigneeId
            note = assigned or "Sin asignar"
        elif action.action == "severity":
            if action.severity is None:
                raise HTTPException(422, "Elige la gravedad.")
            severity = action.severity
            note = f"{severity} · {note}"
        elif action.action == "resolve":
            status = "resolved"
        elif action.action == "reopen":
            status = "open"
            if assigned and not eligible_staff(store, assigned):
                assigned = None

        if row["version"] == 0 and row["resolution"]:
            event(cur, tenant, ticket, "resolve", "owner", str(row["resolved_by"] or "legacy"),
                  row["resolution"], at=row["resolvedAt"])
        cur.execute("""UPDATE support_tickets SET status=%s,severity=%s,assigned_staff_id=%s,version=version+1,
                       resolution=CASE WHEN %s='resolve' THEN %s WHEN %s='reopen' THEN NULL ELSE resolution END,
                       resolved_at=CASE WHEN %s='resolve' THEN clock_timestamp() WHEN %s='reopen' THEN NULL ELSE resolved_at END,
                       resolved_by=CASE WHEN %s='resolve' THEN %s::uuid WHEN %s='reopen' THEN NULL ELSE resolved_by END
                       WHERE id=%s RETURNING version""",
                    (status,severity,assigned, action.action,note,action.action, action.action,action.action,
                     action.action,actor if actor_type=="owner" else None,action.action,ticket))
        version = cur.fetchone()["version"]
        event(cur, tenant, ticket, action.action, actor_type, actor, note)
        return _save_intent(cur, tenant, actor_type, actor, key, payload, {"status": status, "version": version})


def eligible_staff(store, staff_id):
    staff = store.get_staff(staff_id)
    return bool(staff and staff.active and staff.role in AssigneeRoles)


@router.get("/tickets")
def list_tickets(request: Request, response: Response, owner: SessionContext = Depends(require_owner),
                 offset: int = Query(0, ge=0, le=10000), limit: int = Query(30, ge=1, le=100)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        cur.execute("SELECT " + _COLUMNS + " FROM support_tickets ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
                    (limit+1, offset))
        rows = cur.fetchall()
    response.headers["Cache-Control"] = "no-store"
    return {"items": [ticket_record(row) for row in rows[:limit]], "hasMore": len(rows)>limit}


@router.post("/tickets")
def open_ticket(body: OpenTicket, request: Request, key: UUID = Header(alias="Idempotency-Key"),
                owner: SessionContext = Depends(require_owner)):
    payload = body.model_dump(mode="json")
    with _transaction(request,owner.tenant_id,owner.user_id) as cur:
        previous = _intent(cur,owner.tenant_id,"owner",owner.user_id,key,payload)
        if previous is not None:
            return previous
        if body.saleId:
            cur.execute("SELECT 1 FROM sales WHERE id=%s", (body.saleId,))
            if cur.fetchone() is None:
                raise HTTPException(404, "Venta no encontrada.")
        ticket = uuid5(UUID(owner.tenant_id), f"support:{key}")
        cur.execute("""INSERT INTO support_tickets(id,tenant_id,sale_id,note,opened_by,subject,category)
                       VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING RETURNING id""",
                    (ticket,owner.tenant_id,body.saleId,body.note.strip(),owner.user_id,
                     body.subject.strip() if body.subject else None,body.category))
        if cur.fetchone() is None:
            row = load_ticket(cur,ticket)
            if (row["saleId"],row["note"],row["subject"],row["category"]) != (
                body.saleId,body.note.strip(),body.subject.strip() if body.subject else None,body.category
            ):
                raise HTTPException(409,"La clave corresponde a otro ticket.")
        return _save_intent(cur,owner.tenant_id,"owner",owner.user_id,key,payload,{"id": str(ticket)})


@router.get("/tickets/{ticket_id}")
def owner_detail(ticket_id: UUID, request: Request, response: Response, owner: SessionContext = Depends(require_owner),
                 after: int = Query(0, ge=0, le=2**63-1)):
    with _transaction(request,owner.tenant_id,owner.user_id,snapshot=True) as cur:
        response.headers["Cache-Control"] = "no-store"
        return detail(cur,ticket_id,after=after)


@router.post("/tickets/{ticket_id}/actions")
def owner_action(ticket_id: UUID, body: TicketAction, request: Request, key: UUID = Header(alias="Idempotency-Key"),
                 owner: SessionContext = Depends(require_owner)):
    return change_ticket(request,owner.tenant_id,owner.user_id,"owner",ticket_id,body,key)


@router.post("/tickets/{ticket_id}/resolve")
def legacy_resolve(ticket_id: UUID, body: LegacyResolution, request: Request, owner: SessionContext = Depends(require_owner),
                   key: UUID | None = Header(None,alias="Idempotency-Key")):
    return change_ticket(request,owner.tenant_id,owner.user_id,"owner",ticket_id,
                         TicketAction(action="resolve",version=0,message=body.resolution),key or uuid4(),legacy=True)


def sale_trace(cur,sale_id,actor_type):
    cur.execute("""SELECT id,status,payment_method AS "paymentMethod",charged_cents AS "chargedCents",
                          expires_at AS "expiresAt",pey_qr_id,pey_qr_available_at,created_at,
                          pey_lookup_success_at,pey_manual_at,pey_check_until,clock_timestamp() AS db_now
                   FROM sales WHERE id=%s""",(sale_id,))
    sale = cur.fetchone()
    if not sale:
        raise HTTPException(404,"Venta no encontrada.")
    review = review_summary(sale,actor_type)
    visible_sale = {key:sale[key] for key in ("id","status","paymentMethod","chargedCents","expiresAt")}
    cur.execute("""SELECT source,amount_cents AS "amountCents",applied,received_at AS "receivedAt"
                   FROM payments WHERE sale_id=%s ORDER BY received_at DESC LIMIT 100""",(sale_id,))
    payments = cur.fetchall()
    cur.execute("""SELECT outcome,received_at AS "receivedAt" FROM webhook_events
                   WHERE sale_id=%s ORDER BY received_at DESC LIMIT 100""",(sale_id,))
    return {"sale":visible_sale,"payments":payments,"webhooks":cur.fetchall(),"review":review}


@router.get("/sales/{sale_id}")
def owner_trace(sale_id: UUID,request: Request,response: Response,owner: SessionContext = Depends(require_owner)):
    with _transaction(request,owner.tenant_id,owner.user_id,snapshot=True) as cur:
        response.headers["Cache-Control"] = "no-store"
        return sale_trace(cur,sale_id,"owner")


@router.post("/sales/{sale_id}/review")
def owner_review(sale_id: UUID,request: Request,response: Response,owner: SessionContext = Depends(require_owner)):
    response.headers["Cache-Control"] = "no-store"
    return review_payment(request,UUID(owner.tenant_id),sale_id,"owner",owner.user_id)
