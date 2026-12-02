"""Internal staff console with separate credentials and role-based tenant operations.

Salud uses live PostgreSQL support data. Commercial demo sections retain
their labeled fixtures.
"""

from __future__ import annotations

import os
import secrets
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

from .db_pg import set_tenant_context
from .identity import sha256_hex

from .platform_auth import (
    COOKIE_NAME,
    INVITE_TTL_SECONDS,
    PlatformAuth,
    PlatformAuthError,
    ROLE_LABELS,
    ROLES,
    SESSION_TTL_SECONDS,
    SUPER_ROLES,
    Staff,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

# ---------------------------------------------------------------------------
# Section catalog and role mapping
# ---------------------------------------------------------------------------

SECTIONS: list[dict[str, str]] = [
    {
        "id": "salud",
        "title": "Salud",
        "subtitle": "Operaciones y soporte",
        "role": "operations",
        "summary": (
            "Prioriza registros bancarios atrasados, errores de correo, "
            "registros sin sincronizar y conciliaciones pendientes."
        ),
    },
    {
        "id": "crecimiento",
        "title": "Crecimiento",
        "subtitle": "Marketing y embudo",
        "role": "marketing",
        "summary": (
            "Embudo por campaña, activación, retención y costo de adquisición."
        ),
    },
    {
        "id": "ingresos",
        "title": "Ingresos",
        "subtitle": "Ingreso SaaS y finanzas",
        "role": "finance",
        "summary": (
            "Libro de cargos y reembolsos de Control; interés de Formalización "
            "y dossier sin ingreso hasta el evento financiero."
        ),
    },
    {
        "id": "datos",
        "title": "Datos",
        "subtitle": "Comunidad, socios y analista",
        "role": "analyst",
        "summary": (
            "Viabilidad del producto de datos, supresión y celdas publicables."
        ),
    },
]

SECTION_BY_ID = {section["id"]: section for section in SECTIONS}

# Owners and administrators may open every section; a functional role may open
# only its own.
_SUPER_ROLES = {"owner", "admin"}


def _role_allows(role: str, section_role: str) -> bool:
    return role in _SUPER_ROLES or role == section_role


# ---------------------------------------------------------------------------
# SIMULADO fixtures (28-day snapshot, docs/produccion/d3-comercial.md)
# ---------------------------------------------------------------------------

# Amounts are integer MXN cents. Counts/percentages are plain numbers.
_FIXTURES: dict[str, dict[str, Any]] = {
    "salud": {
        "blocks": [
            {
                "type": "metric",
                "label": "Conciliación CoDi pendiente",
                "value": 200000,  # MXN 2,000 = 20,000 etiquetado - 18,000 confirmado
                "kind": "moneyCents",
                "note": "MXN 20,000 etiquetado CoDi - MXN 18,000 confirmado por pey",
            },
            {
                "type": "metric",
                "label": "% confirmado por monto CoDi",
                "value": 90,
                "kind": "percent",
                "note": "18,000 / 20,000 (solo dentro del subconjunto CoDi)",
            },
            {
                "type": "table",
                "columns": ["Prioridad", "Código de causa", "Conteo", "Antigüedad", "Siguiente acción"],
                "rows": [
                    ["Alta", "coDi_pending", "MXN 2,000", "2 días", "Conciliar contra el QR del cobro"],
                    ["Media", "bank_late", "—", "—", "Datos bancarios enmascarados"],
                    ["Media", "email_failure", "—", "—", "Reintentar envío y registrar causa"],
                    ["Baja", "register_unsynced", "—", "—", "Sincronizar registro al volver la señal"],
                ],
            },
            {
                "type": "note",
                "level": "info",
                "text": (
                    "Los datos bancarios se enmascaran en esta vista. El acceso "
                    "a un incidente por tienda requiere razón y trazabilidad."
                ),
            },
        ],
    },
    "crecimiento": {
        "blocks": [
            {
                "type": "metric",
                "label": "Leads únicos (A + B)",
                "value": 130,
                "kind": "count",
                "note": "100 + 40 - 10 leads compartidos",
            },
            {
                "type": "funnel",
                "campaigns": [
                    {
                        "name": "A",
                        "stages": [
                            {"label": "Leads", "value": 100},
                            {"label": "CTA", "value": 30},
                            {"label": "Registro", "value": 12},
                            {"label": "Pago", "value": 4},
                        ],
                    },
                    {
                        "name": "B",
                        "stages": [
                            {"label": "Leads", "value": 40},
                            {"label": "CTA", "value": 20},
                            {"label": "Registro", "value": 14},
                            {"label": "Pago", "value": 3},
                        ],
                    },
                ],
            },
            {
                "type": "table",
                "columns": ["Campaña", "Leads", "Pagadores", "Tasa lead a pago bruta"],
                "rows": [
                    ["A", "100", "4", "4.0%"],
                    ["B", "40", "3", "7.5%"],
                ],
            },
            {
                "type": "note",
                "level": "warn",
                "text": (
                    "Sin ganador causal: muestras chicas, solape de 10 leads sin "
                    "resolver y reembolsos sin canal no asignados a A ni a B."
                ),
            },
            {
                "type": "metric",
                "label": "CAC",
                "value": None,
                "kind": "text",
                "note": "Sin datos suficientes (sin gasto completo ni atribución confiable)",
            },
        ],
    },
    "ingresos": {
        "blocks": [
            {
                "type": "metric",
                "label": "Control bruto",
                "value": 104300,  # 7 x MXN 149
                "kind": "moneyCents",
                "note": "7 cobros x MXN 149",
            },
            {
                "type": "metric",
                "label": "Reembolsos liquidados",
                "value": 29800,  # 2 x MXN 149
                "kind": "moneyCents",
                "note": "2 reembolsos completos x MXN 149",
            },
            {
                "type": "metric",
                "label": "Control neto cobrado",
                "value": 74500,  # 1,043 - 298
                "kind": "moneyCents",
                "note": "Bruto 1,043 - reembolsos 298",
            },
            {
                "type": "metric",
                "label": "Formalización",
                "value": 0,
                "kind": "moneyCents",
                "note": "3 expresiones de interés no son ingreso",
            },
            {
                "type": "metric",
                "label": "Dossier financiero",
                "value": 0,
                "kind": "moneyCents",
                "note": "2 solicitudes ficticias, sin destinatario ni cargo",
            },
            {
                "type": "note",
                "level": "info",
                "text": (
                    "No se calcula rentabilidad sin costos (soporte, "
                    "adquisición). Un reembolso no prueba cancelación."
                ),
            },
        ],
    },
    "datos": {
        "blocks": [
            {
                "type": "empty",
                "message": (
                    "Sin celdas publicables. No hay fuentes de datos agregadas "
                    "reales todavía; ambas salidas externas quedan suprimidas."
                ),
            },
            {
                "type": "table",
                "columns": ["Concepto", "Valor"],
                "rows": [
                    ["Tiendas invitadas / aceptadas", "20 / 8"],
                    ["Zonas observadas", "6 y 2"],
                    ["Contribución máxima de una tienda", "70% de una zona"],
                ],
            },
            {
                "type": "note",
                "level": "warn",
                "text": (
                    "Suprimidas ambas salidas externas, incluidos los porcentajes "
                    "derivados (al menos 10 por celda y contribución de 25% como "
                    "máximo; se revisa la concentración aun cumpliendo el umbral)."
                ),
            },
            {
                "type": "table",
                "columns": ["Agotados", "Antes", "Después"],
                "rows": [
                    ["Tasa", "15 / 100 = 15%", "9 / 70 = 12.86%"],
                    ["Denominador (ítem-días)", "100", "70"],
                ],
            },
            {
                "type": "note",
                "level": "info",
                "text": (
                    "No se infiere mejora causal: la cobertura cayó de 100 a 70 "
                    "ítem-días observados. Se muestran ambos denominadores."
                ),
            },
        ],
    },
}


def _envelope(section_id: str, empty: bool) -> dict[str, Any]:
    section = SECTION_BY_ID[section_id]
    payload: dict[str, Any] = {
        "simulado": True,
        "section": section_id,
        "title": section["title"],
        "subtitle": section["subtitle"],
        "role": section["role"],
        "empty": empty,
        "emptyMessage": None,
        "lastCalcAt": None,  # no real aggregate data source yet
        "delayed": False,
        "blocks": [] if empty else _FIXTURES[section_id]["blocks"],
    }
    if empty:
        payload["emptyMessage"] = (
            "Sin datos para esta sección (SIMULADO). "
            "No hay fuentes de datos agregadas reales todavía."
        )
    return payload


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class ProvisionTenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    ownerName: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=300)


class OwnerEnrollmentIn(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class LoginIn(BaseModel):
    email: str
    password: str


class SetupIn(BaseModel):
    name: str = ""
    email: str
    password: str


class PasswordIn(BaseModel):
    currentPassword: str
    newPassword: str


class InviteIn(BaseModel):
    email: str
    name: str = ""
    role: str


class AcceptInviteIn(BaseModel):
    name: str = ""
    password: str


class StaffPatchIn(BaseModel):
    role: str | None = None
    active: bool | None = None


# ---------------------------------------------------------------------------
# Cookie + session helpers
# ---------------------------------------------------------------------------


def _request_is_https(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded == "https"


def _set_session_cookie(
    response: Response, request: Request, token: str
) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=_request_is_https(request),
        samesite="lax",
        path="/",
    )


def _require_staff(
    request: Request, store: PlatformAuth, roles: set[str] | None = None, *, allow_rotation: bool = False
) -> Staff:
    staff = store.session_staff(request.cookies.get(COOKIE_NAME))
    if staff is None:
        raise HTTPException(
            status_code=401,
            detail="Inicia sesión con tu cuenta del equipo Abarpay.",
        )
    if staff.must_change_password and not allow_rotation:
        raise HTTPException(403, "Cambia tu contraseña para continuar.")
    if roles is not None and staff.role not in roles:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "insufficient_access",
                "message": "Tu cuenta no tiene permiso para esta sección.",
                "requiredRole": sorted(roles),
            },
        )
    return staff


# ---------------------------------------------------------------------------
# register(app)
# ---------------------------------------------------------------------------


class TicketAccess(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class TicketAction(BaseModel):
    action: Literal["assign", "prioritize", "note", "update", "resolve", "reopen"]
    message: str = Field("", max_length=1000)
    staffId: str | None = Field(None, max_length=32)
    severity: int | None = Field(None, ge=1, le=3)


def register(app: Any) -> None:
    settings = getattr(app.state, "settings", None)
    db_path = Path(
        getattr(settings, "db_path", None) or Path("server") / "data" / "abarpay.db"
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = PlatformAuth(db_path)
    store.ensure_schema()
    store.bootstrap(os.environ)
    app.state.platform_auth = store

    api = APIRouter(prefix="/api/platform")

    def auth_error(error: PlatformAuthError) -> HTTPException:
        return HTTPException(status_code=error.status_code, detail=str(error))

    # -- authentication -------------------------------------------------
    @api.get("/auth/me")
    def auth_me(request: Request) -> JSONResponse:
        staff = store.session_staff(request.cookies.get(COOKIE_NAME))
        staff_count = store.count_staff()
        return JSONResponse(
            content={
                "authenticated": staff is not None,
                "configured": staff_count > 0,
                "setupOpen": staff_count == 0
                and os.environ.get("ABARPAY_PLATFORM_SETUP_OPEN", "").strip() == "1",
                "staff": staff.payload() if staff else None,
            }
        )

    @api.post("/auth/setup", status_code=201)
    def auth_setup(body: SetupIn, request: Request) -> JSONResponse:
        if os.environ.get("ABARPAY_PLATFORM_SETUP_OPEN", "").strip() != "1":
            raise HTTPException(
                status_code=403,
                detail="El alta inicial está cerrada. Pide una invitación al propietario.",
            )
        try:
            staff = store.create_owner(
                email=body.email, name=body.name, password=body.password
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        token = store.create_session(staff.id)
        payload = JSONResponse(
            status_code=201, content={"staff": staff.payload()}
        )
        _set_session_cookie(payload, request, token)
        return payload

    @api.post("/auth/login")
    def auth_login(body: LoginIn, request: Request) -> JSONResponse:
        client_ip = (request.client.host if request.client else "") or ""
        try:
            staff = store.authenticate(
                body.email, body.password, client_ip=client_ip
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        if staff is None:
            raise HTTPException(
                status_code=401, detail="Correo o contraseña incorrectos."
            )
        token = store.create_session(staff.id)
        payload = JSONResponse(content={"staff": staff.payload()})
        _set_session_cookie(payload, request, token)
        return payload

    @api.post("/auth/logout", status_code=204)
    def auth_logout(request: Request) -> Response:
        store.revoke_session(request.cookies.get(COOKIE_NAME))
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.delete_cookie(
            COOKIE_NAME, httponly=True, samesite="lax", path="/"
        )
        return response

    @api.post("/auth/password")
    def auth_password(body: PasswordIn, request: Request) -> JSONResponse:
        staff = _require_staff(request, store, allow_rotation=True)
        token = request.cookies.get(COOKIE_NAME)
        try:
            store.change_password(
                staff.id,
                body.currentPassword,
                body.newPassword,
                keep_token=token,
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        updated = store.get_staff(staff.id)
        return JSONResponse(
            content={"staff": updated.payload() if updated else staff.payload()}
        )

    # -- team -----------------------------------------------------------
    @api.get("/team")
    def team_list(request: Request) -> JSONResponse:
        _require_staff(request, store, set(SUPER_ROLES))
        return JSONResponse(
            content={
                "items": store.list_staff(),
                "roles": [
                    {"id": role, "label": ROLE_LABELS[role]} for role in ROLES
                ],
            }
        )

    @api.post("/team/invites", status_code=201)
    def team_invite(body: InviteIn, request: Request) -> JSONResponse:
        actor = _require_staff(request, store, set(SUPER_ROLES))
        try:
            token, expires = store.invite(
                email=body.email, name=body.name, role=body.role, actor=actor
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        return JSONResponse(
            status_code=201,
            content={
                "inviteUrl": "/platform/invite/" + token,
                "expiresAt": expires.isoformat(timespec="seconds"),
            },
        )

    @api.get("/team/invites/{token}")
    def team_invite_preview(token: str) -> JSONResponse:
        try:
            return JSONResponse(content=store.invite_preview(token))
        except PlatformAuthError as error:
            raise auth_error(error) from error

    @api.post("/team/invites/{token}")
    def team_invite_accept(
        token: str, body: AcceptInviteIn, request: Request
    ) -> JSONResponse:
        try:
            staff = store.accept_invite(
                token, name=body.name, password=body.password
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        session = store.create_session(staff.id)
        payload = JSONResponse(content={"staff": staff.payload()})
        _set_session_cookie(payload, request, session)
        return payload

    @api.delete("/team/{staff_id}/invites")
    def team_cancel_invites(staff_id: str, request: Request) -> JSONResponse:
        actor = _require_staff(request, store, set(SUPER_ROLES))
        try:
            canceled = store.cancel_invites(staff_id, actor=actor)
        except PlatformAuthError as error:
            raise auth_error(error) from error
        return JSONResponse({"canceled": canceled}, headers={"Cache-Control": "no-store"})

    @api.patch("/team/{staff_id}")
    def team_patch(
        staff_id: str, body: StaffPatchIn, request: Request
    ) -> JSONResponse:
        actor = _require_staff(request, store, set(SUPER_ROLES))
        try:
            staff = store.patch_staff(
                staff_id, actor=actor, role=body.role, active=body.active
            )
        except PlatformAuthError as error:
            raise auth_error(error) from error
        return JSONResponse(content={"staff": staff.payload()})

    def management_reader(request: Request):
        staff = _require_staff(request, store, set(SUPER_ROLES) | {"operations"})
        pool = getattr(request.app.state, "pool", None)
        if pool is None:
            raise HTTPException(404, "Management requiere PostgreSQL.")
        return staff, pool

    @api.get("/management/tenants")
    def management_tenants(request: Request, q: str = "", offset: int = 0) -> JSONResponse:
        staff, pool = management_reader(request)
        if not 0 <= offset <= 10000 or len(q) > 120:
            raise HTTPException(422, "Revisa la búsqueda e intenta de nuevo.")
        pattern = q.strip()
        with pool.connection() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows = conn.execute(
                """SELECT id, name, status, timezone, owner_auth.tenant_owner_enrolled(id) FROM tenants
                   WHERE strpos(lower(name), lower(%s)) > 0 OR id::text = %s
                       OR %s = ''
                   ORDER BY lower(name), id LIMIT 51 OFFSET %s""",
                (pattern, pattern, pattern, offset),
            ).fetchall()
            items = []
            for tenant, name, status, timezone, enrolled in rows[:50]:
                set_tenant_context(conn, tenant_id=str(tenant), user_id="")
                first_employee, last_payment, tickets = conn.execute("""
                    SELECT owner_auth.tenant_employee_linked(%s), (
                        SELECT max(p.received_at) FROM payments p JOIN sales s
                            ON (s.tenant_id,s.id) = (p.tenant_id,p.sale_id)
                        WHERE p.tenant_id=%s AND s.status='paid_pey' AND p.applied
                          AND p.source IN ('webhook','reconcile')
                    ), (SELECT count(*) FROM support_tickets WHERE tenant_id=%s AND status='open')
                """, (tenant, tenant, tenant)).fetchone()
                items.append({
                    "id": str(tenant), "name": name, "status": status, "timezone": timezone,
                    "codiConfigured": tenant in request.app.state.codi_active, "ownerEnrolled": enrolled,
                    "employeeLinked": first_employee, "lastVerifiedPaymentAt": last_payment.isoformat() if last_payment else None,
                    "openTicketCount": tickets,
                })
        return JSONResponse(content={
            "items": items,
            "hasMore": len(rows) > 50,
            "canProvision": request.app.state.private_owner_enrollment and staff.role in SUPER_ROLES,
            "canReadAudit": staff.role in SUPER_ROLES,
        }, headers={"Cache-Control": "no-store"})

    @api.get("/management/tenants/{tenant_id}/support")
    def management_support(tenant_id: UUID, request: Request, offset: int = 0):
        _, pool = management_reader(request)
        if not 0 <= offset <= 10000:
            raise HTTPException(422, "Revisa la página de tickets.")
        with pool.connection() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            set_tenant_context(conn, tenant_id=str(tenant_id), user_id="")
            tenant = conn.execute("SELECT name FROM tenants WHERE id=%s", (tenant_id,)).fetchone()
            if not tenant:
                raise HTTPException(404, "Comercio no encontrado.")
            rows = conn.execute("""
                SELECT t.id,t.sale_id,t.created_at,s.status FROM support_tickets t
                LEFT JOIN sales s ON (s.tenant_id,s.id)=(t.tenant_id,t.sale_id)
                WHERE t.tenant_id=%s AND t.status='open'
                ORDER BY t.created_at,t.id LIMIT 51 OFFSET %s
            """, (tenant_id, offset)).fetchall()
        return JSONResponse({
            "name": tenant[0], "hasMore": len(rows) > 50,
            "items": [{"id": str(ticket), "saleId": str(sale) if sale else None,
                       "createdAt": created.isoformat(), "saleStatus": status}
                      for ticket, sale, created, status in rows[:50]],
        }, headers={"Cache-Control": "no-store"})

    @api.get("/management/support")
    def support_queue(
        request: Request, status: Literal["open", "resolved"] = "open",
        tenant: UUID | None = None, business: str | None = Query(None, max_length=120),
        category: Literal["access", "payments", "inventory", "purchases"] | None = None,
        severity: int | None = Query(None, ge=1, le=3),
        offset: int = Query(0, ge=0, le=10000), limit: int = Query(25, ge=1, le=50),
    ):
        _, pool = management_reader(request)
        with pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM owner_auth.support_queue(%s,%s,%s,%s,%s::smallint,%s,%s)",
                (status, tenant, business.strip() if business else None, category, severity, limit + 1, offset),
            ).fetchall()
        return JSONResponse({
            "simulado": False, "hasMore": len(rows) > limit,
            "items": [{"id": str(ticket), "tenantId": str(tenant_id), "business": name,
                       "category": cause, "severity": priority, "status": state,
                       "assignedStaffId": assigned, "createdAt": created.isoformat()}
                      for ticket, tenant_id, name, cause, priority, state, assigned, created in rows[:limit]],
        }, headers={"Cache-Control": "no-store"})

    def require_platform_origin(request: Request):
        base = os.environ.get("PUBLIC_BASE_URL") or str(request.base_url)
        if request.headers.get("origin") != base.rstrip("/"):
            raise HTTPException(403, "Abre esta operación desde la consola Abarpay.")

    @api.post("/management/tenants/{tenant_id}/support/{ticket_id}/view")
    def staff_view_ticket(tenant_id: UUID, ticket_id: UUID, body: TicketAccess, request: Request):
        staff, pool = management_reader(request)
        require_platform_origin(request)
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "Describe el motivo de acceso.")
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            set_tenant_context(conn, tenant_id=str(tenant_id), user_id="")
            cur.execute("""SELECT t.id,t.note,t.sale_id AS "saleId",t.status,t.category,t.severity,t.resolution,
                                  t.assigned_staff_id AS "assignedStaffId", s.payment_method AS "paymentMethod",
                                  s.pey_last_verified_at AS "lastSuccessfulCheckAt"
                           FROM support_tickets t LEFT JOIN sales s
                           ON (s.tenant_id,s.id)=(t.tenant_id,t.sale_id)
                           WHERE t.tenant_id=%s AND t.id=%s""", (tenant_id, ticket_id))
            ticket = cur.fetchone()
            if not ticket:
                raise HTTPException(404, "Ticket no encontrado.")
            cur.execute("""INSERT INTO support_ticket_events (id,tenant_id,ticket_id,staff_id,action,message)
                           VALUES (%s,%s,%s,%s,'view',%s)""", (uuid4(), tenant_id, ticket_id, staff.id, reason))
            cur.execute("""SELECT staff_id AS "staffId",action,message,severity,assigned_staff_id AS "assignedStaffId",
                                  created_at AS "createdAt"
                           FROM support_ticket_events WHERE tenant_id=%s AND ticket_id=%s AND action<>'view'
                           ORDER BY created_at DESC,id DESC LIMIT 100""", (tenant_id, ticket_id))
            events = cur.fetchall()
        return {"ticket": ticket, "events": events,
                "assignees": [{"id": person["id"], "name": person["name"]} for person in store.list_staff()
                              if person["active"] and not person["mustChangePassword"]
                              and person["role"] in SUPER_ROLES | {"operations"}]}

    @api.post("/management/tenants/{tenant_id}/support/{ticket_id}/actions")
    def staff_act_on_ticket(
        tenant_id: UUID, ticket_id: UUID, body: TicketAction, request: Request,
        key: UUID = Header(alias="Idempotency-Key"),
    ):
        staff, pool = management_reader(request)
        require_platform_origin(request)
        message = body.message.strip()
        if body.action != "assign" and (not message or body.staffId is not None):
            raise HTTPException(422, "Describe la acción.")
        if (body.action == "prioritize") != (body.severity is not None):
            raise HTTPException(422, "Selecciona la prioridad al cambiarla.")
        if body.action == "assign" and body.staffId is not None:
            assignee = store.get_staff(body.staffId)
            if not assignee or not assignee.active or assignee.must_change_password or assignee.role not in SUPER_ROLES | {"operations"}:
                raise HTTPException(422, "Selecciona una persona activa de soporte.")
        event_id = uuid5(NAMESPACE_URL, f"support:{tenant_id}:{ticket_id}:{staff.id}:{key}")
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            set_tenant_context(conn, tenant_id=str(tenant_id), user_id="")
            cur.execute("SELECT status FROM support_tickets WHERE tenant_id=%s AND id=%s FOR UPDATE", (tenant_id, ticket_id))
            ticket = cur.fetchone()
            if not ticket:
                raise HTTPException(404, "Ticket no encontrado.")
            cur.execute("SELECT action,message,assigned_staff_id,severity FROM support_ticket_events WHERE id=%s", (event_id,))
            prior = cur.fetchone()
            if prior:
                if (prior["action"], prior["message"], prior["assigned_staff_id"], prior["severity"]) != (
                    body.action, message, body.staffId, body.severity,
                ):
                    raise HTTPException(409, "La clave corresponde a otra acción.")
                return {"id": event_id}
            if body.action == "resolve":
                if ticket["status"] != "open":
                    raise HTTPException(409, "El ticket ya está resuelto.")
                cur.execute("""UPDATE support_tickets SET status='resolved',resolution=%s,resolved_by=NULL,resolved_at=now()
                               WHERE tenant_id=%s AND id=%s""", (message, tenant_id, ticket_id))
            elif body.action == "reopen":
                if ticket["status"] != "resolved":
                    raise HTTPException(409, "El ticket ya está abierto.")
                cur.execute("""UPDATE support_tickets SET status='open',resolution=NULL,resolved_by=NULL,resolved_at=NULL
                               WHERE tenant_id=%s AND id=%s""", (tenant_id, ticket_id))
            elif body.action == "assign":
                cur.execute("UPDATE support_tickets SET assigned_staff_id=%s WHERE tenant_id=%s AND id=%s",
                            (body.staffId, tenant_id, ticket_id))
            elif body.action == "prioritize":
                cur.execute("UPDATE support_tickets SET severity=%s WHERE tenant_id=%s AND id=%s",
                            (body.severity, tenant_id, ticket_id))
            cur.execute("""INSERT INTO support_ticket_events
                           (id,tenant_id,ticket_id,staff_id,action,message,assigned_staff_id,severity)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (event_id, tenant_id, ticket_id, staff.id, body.action, message, body.staffId, body.severity))
        return {"id": event_id}

    @api.post("/management/tenants/{tenant_id}/support/{ticket_id}/reconcile")
    def staff_check_charge(tenant_id: UUID, ticket_id: UUID, body: TicketAccess, request: Request):
        from .codi_pg import reconcile_charge, reconciliation_summary

        staff, pool = management_reader(request)
        require_platform_origin(request)
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "Describe el motivo de conciliación.")
        with pool.connection() as conn:
            set_tenant_context(conn, tenant_id=str(tenant_id), user_id="")
            row = conn.execute("""SELECT s.id FROM support_tickets t JOIN sales s
                                  ON (t.tenant_id,t.sale_id)=(s.tenant_id,s.id)
                                  WHERE t.tenant_id=%s AND t.id=%s AND s.payment_method='pey'""",
                               (tenant_id, ticket_id)).fetchone()
            if not row:
                raise HTTPException(404, "No hay un cobro CoDi vinculado a este ticket.")
            conn.execute("""INSERT INTO owner_auth.management_audit (staff_id,tenant_id,action,reason)
                            VALUES (%s,%s,'codi_reconciliation_requested',%s)""",
                         (staff.id, tenant_id, reason))
        return reconciliation_summary(reconcile_charge(request, tenant_id, row[0]))

    def management_write(request: Request):
        staff = _require_staff(request, store, set(SUPER_ROLES))
        require_platform_origin(request)
        if not getattr(request.app.state, "private_owner_enrollment", False):
            raise HTTPException(404, "El aprovisionamiento privado aún no está habilitado.")
        return staff, request.app.state.pool

    def audit(conn, staff, tenant, action, reason):
        conn.execute("""INSERT INTO owner_auth.management_audit (staff_id,tenant_id,action,reason)
                        VALUES (%s,%s,%s,%s)""", (str(staff.id), tenant, action, reason))

    @api.post("/management/tenants", status_code=201)
    def provision_tenant(body: ProvisionTenantIn, request: Request, key: UUID = Header(alias="Idempotency-Key")):
        staff, pool = management_write(request)
        name, owner, reason = body.name.strip(), body.ownerName.strip(), body.reason.strip()
        if not name or not owner or not reason:
            raise HTTPException(422, "Completa el comercio, el dueño y el motivo.")
        slug = "management-" + uuid5(NAMESPACE_URL, f"abarpay:{staff.id}:{key}").hex
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (slug,))
            row = conn.execute("SELECT id,name FROM tenants WHERE slug=%s", (slug,)).fetchone()
            if row:
                if row[1] != name:
                    raise HTTPException(409, "La clave corresponde a otro comercio.")
                return {"id": str(row[0]), "name": row[1]}
            tenant, _, _ = conn.execute(
                """SELECT * FROM public.signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')""",
                (str(uuid4()), owner, slug, name, name),
            ).fetchone()
            audit(conn, staff, tenant, "tenant_provisioned", reason)
        return {"id": str(tenant), "name": name}

    @api.post("/management/tenants/{tenant_id}/owner-enrollment")
    def issue_owner_enrollment(tenant_id: UUID, body: OwnerEnrollmentIn, request: Request):
        staff, pool = management_write(request)
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "Escribe el motivo de la inscripción.")
        code = secrets.token_urlsafe(32)
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"owner-enrollment:{tenant_id}",))
            row = conn.execute(
                """SELECT o.user_id,o.enrolled FROM tenants t
                   CROSS JOIN LATERAL owner_auth.management_owner(t.id) o
                   WHERE t.id=%s AND t.status='active'""", (tenant_id,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Comercio activo con dueño no encontrado.")
            user, enrolled = row
            if enrolled:
                raise HTTPException(409, "El dueño ya tiene un dispositivo vinculado.")
            conn.execute("""UPDATE owner_auth.private_enrollments SET expires_at=now()
                            WHERE user_id=%s AND used_at IS NULL AND expires_at>now()""", (user,))
            if conn.execute("SELECT enrolled FROM owner_auth.management_owner(%s)", (tenant_id,)).fetchone()[0]:
                raise HTTPException(409, "El dueño ya tiene un dispositivo vinculado.")
            expires = conn.execute(
                """INSERT INTO owner_auth.private_enrollments (code_hash,user_id,expires_at)
                   VALUES (%s,%s,now()+interval '15 minutes') RETURNING expires_at""", (sha256_hex(code), user),
            ).fetchone()[0]
            audit(conn, staff, tenant_id, "owner_enrollment_issued", reason)
        return JSONResponse(content={"code": code, "expiresAt": expires.isoformat()},
                            headers={"Cache-Control": "no-store"})

    @api.delete("/management/tenants/{tenant_id}/owner-enrollment")
    def revoke_owner_enrollment(tenant_id: UUID, body: OwnerEnrollmentIn, request: Request):
        staff, pool = management_write(request)
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "Escribe el motivo de la revocación.")
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"owner-enrollment:{tenant_id}",))
            changed = conn.execute(
                """UPDATE owner_auth.private_enrollments SET expires_at=now()
                   WHERE user_id=(SELECT user_id FROM owner_auth.management_owner(%s))
                     AND used_at IS NULL AND expires_at>now() RETURNING 1""", (tenant_id,),
            ).fetchall()
            if changed:
                audit(conn, staff, tenant_id, "owner_enrollment_revoked", reason)
        return JSONResponse(content={"revoked": bool(changed)}, headers={"Cache-Control": "no-store"})

    @api.get("/management/tenants/{tenant_id}/audit")
    def management_audit(tenant_id: UUID, request: Request):
        _require_staff(request, store, set(SUPER_ROLES))
        pool = getattr(request.app.state, "pool", None)
        if pool is None:
            raise HTTPException(404, "Management requiere PostgreSQL.")
        with pool.connection() as conn:
            rows = conn.execute(
                """SELECT staff_id,action,reason,created_at FROM owner_auth.management_audit
                   WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 50""", (tenant_id,),
            ).fetchall()
        return JSONResponse(content={"items": [
            {"staffId": staff, "action": action, "reason": reason, "createdAt": date.isoformat()}
            for staff, action, reason, date in rows
        ]}, headers={"Cache-Control": "no-store"})

    # -- catalog and sections -------------------------------------------
    @api.get("/meta")
    def platform_meta() -> JSONResponse:
        return JSONResponse(
            content={"simulado": True, "sections": SECTIONS, "roles": list(ROLES)}
        )

    @api.get("/{section_id}")
    def platform_section(
        section_id: str, request: Request, fixture: str = "data"
    ) -> JSONResponse:
        if section_id not in SECTION_BY_ID:
            raise HTTPException(status_code=404, detail="Sección no encontrada")
        section = SECTION_BY_ID[section_id]
        staff = _require_staff(request, store)
        if not _role_allows(staff.role, section["role"]):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "insufficient_access",
                    "message": "Tu cuenta no tiene permiso para esta sección.",
                    "providedRole": staff.role,
                    "requiredRole": section["role"],
                },
            )
        if section_id == "salud" and getattr(request.app.state, "pool", None) is not None:
            return support_queue(request, "open", None, None, None, None, 0, 25)
        empty = fixture.strip().lower() == "empty"
        return JSONResponse(content=_envelope(section_id, empty))

    # -- pages -----------------------------------------------------------
    @app.get("/platform", include_in_schema=False)
    def platform_page(request: Request) -> FileResponse:
        return _serve_page(request)

    @app.get("/platform/", include_in_schema=False)
    def platform_page_slash() -> RedirectResponse:
        return RedirectResponse(url="/platform")

    @app.get("/platform/invite/{token}", include_in_schema=False)
    def platform_invite_page(token: str, request: Request) -> FileResponse:
        return _serve_page(request)

    app.include_router(api)


def _serve_page(request: Request) -> FileResponse:
    static_dir = Path(
        getattr(getattr(request.app.state, "settings", None), "static_dir", None)
        or STATIC_DIR
    )
    page = static_dir / "platform.html"
    if not page.exists():
        raise HTTPException(status_code=500, detail="Consola de plataforma no instalada")
    return FileResponse(
        page, media_type="text/html", headers={"Cache-Control": "no-store"}
    )
