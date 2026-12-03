"""Employee mobile operations backed by the same audited ledgers.

A verified Abarpay phone bearer resolves its membership for the tenant in the
path. The live membership and the relevant permission flag are re-read on every
request, so a revocation or downgrade takes effect without a new token.
"""

from dataclasses import dataclass
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from .auth_routes import IdentityContext, require_identity
from .owner_operations_pg import (
    _transaction,
    FiadoCharge,
    FiadoEntryCreate,
    StockAdjust,
    add_fiado_entry,
    adjust_stock,
    customer_detail,
    list_customers,
    list_inventory,
    request_fiado_override,
)
from .owner_phone import MobileIdentity

router = APIRouter(prefix="/api/employee")
mobile_fiado_router = APIRouter(prefix="/api/mobile")


@dataclass(frozen=True)
class EmployeeContext:
    tenant_id: str
    user_id: str


def _require_employee(permission: str):
    def dependency(
        tenant_id: UUID,
        request: Request,
        ctx: IdentityContext = Depends(require_identity),
    ) -> EmployeeContext:
        if not isinstance(ctx.token, MobileIdentity):
            raise HTTPException(403, "Entra desde tu celular vinculado.")
        service = request.app.state.identity_service
        membership = service.select_tenant(ctx.user.id, str(tenant_id))
        if membership.role != "employee" or not getattr(membership, permission):
            raise HTTPException(403, "No tienes permiso para esta acción.")
        return EmployeeContext(tenant_id=str(tenant_id), user_id=ctx.user.id)

    return dependency


@router.get("/{tenant_id}/inventory")
def employee_inventory(
    request: Request,
    actor: EmployeeContext = Depends(_require_employee("can_inventory")),
):
    return list_inventory(request, actor.tenant_id, actor.user_id)


@router.post("/{tenant_id}/inventory/{product_id}/adjust")
def employee_adjust_stock(
    product_id: UUID,
    request: Request,
    body: StockAdjust,
    key: UUID = Header(alias="Idempotency-Key"),
    actor: EmployeeContext = Depends(_require_employee("can_inventory")),
):
    return adjust_stock(request, actor.tenant_id, actor.user_id, product_id, body, key)


@router.get("/{tenant_id}/fiado/customers")
def employee_customers(
    request: Request,
    actor: EmployeeContext = Depends(_require_employee("can_fiado")),
):
    return list_customers(request, actor.tenant_id, actor.user_id)


@router.get("/{tenant_id}/fiado/customers/{customer_id}")
def employee_customer_detail(
    customer_id: UUID,
    request: Request,
    actor: EmployeeContext = Depends(_require_employee("can_fiado")),
):
    return customer_detail(request, actor.tenant_id, actor.user_id, customer_id)


@router.post("/{tenant_id}/fiado/customers/{customer_id}/entries")
def employee_add_fiado_entry(
    customer_id: UUID,
    request: Request,
    body: FiadoEntryCreate,
    key: UUID = Header(alias="Idempotency-Key"),
    actor: EmployeeContext = Depends(_require_employee("can_fiado")),
):
    return add_fiado_entry(request, actor.tenant_id, actor.user_id, customer_id, body, key)


def _require_mobile_fiado(
    tenant_id: UUID, request: Request, ctx: IdentityContext = Depends(require_identity),
) -> EmployeeContext:
    if not isinstance(ctx.token, MobileIdentity):
        raise HTTPException(403, "Entra desde tu celular vinculado.")
    tenant = str(tenant_id)
    membership = request.app.state.identity_service.select_tenant(ctx.user.id, tenant)
    if membership.role != "owner" and not (membership.role == "employee" and membership.can_fiado):
        raise HTTPException(403, "No tienes permiso para registrar fiado.")
    return EmployeeContext(tenant, ctx.user.id)


@mobile_fiado_router.get("/{tenant_id}/fiado/customers")
def mobile_fiado_customers(request: Request, actor: EmployeeContext = Depends(_require_mobile_fiado)):
    with _transaction(request, actor.tenant_id, actor.user_id) as cursor:
        cursor.execute("SELECT id, name FROM fiado_customers WHERE active ORDER BY lower(name), id")
        return {"items": cursor.fetchall()}


@mobile_fiado_router.get("/{tenant_id}/fiado/customers/{customer_id}")
def mobile_fiado_detail(
    customer_id: UUID, request: Request, actor: EmployeeContext = Depends(_require_mobile_fiado),
):
    return customer_detail(request, actor.tenant_id, actor.user_id, customer_id)


@mobile_fiado_router.post("/{tenant_id}/fiado/customers/{customer_id}/entries")
def mobile_fiado_write(
    customer_id: UUID, request: Request, body: FiadoEntryCreate,
    key: UUID = Header(alias="Idempotency-Key"), actor: EmployeeContext = Depends(_require_mobile_fiado),
):
    if body.kind == "payment" and body.paymentMethod is None:
        raise HTTPException(422, "Elige el método de pago del abono.")
    return add_fiado_entry(request, actor.tenant_id, actor.user_id, customer_id, body, key)


@mobile_fiado_router.post("/{tenant_id}/fiado/customers/{customer_id}/override-requests")
def mobile_fiado_override_request(
    customer_id: UUID, request: Request, body: FiadoCharge,
    key: UUID = Header(alias="Idempotency-Key"), actor: EmployeeContext = Depends(_require_mobile_fiado),
):
    return request_fiado_override(request, actor.tenant_id, actor.user_id, customer_id, body, key)


@router.get("/{tenant_id}/tasks")
def employee_tasks(tenant_id: UUID, request: Request, ctx: IdentityContext = Depends(require_identity)):
    if not isinstance(ctx.token, MobileIdentity):
        raise HTTPException(403, "Entra desde tu celular vinculado.")
    service: IdentityService = request.app.state.identity_service
    if service.select_tenant(ctx.user.id, str(tenant_id)).role != "employee":
        raise HTTPException(403, "Abre las tareas de tu turno.")
    with _transaction(request, str(tenant_id), ctx.user.id, snapshot=True) as cur:
        cur.execute("""SELECT d.id,d.title FROM day_tasks d JOIN memberships m
                       ON (d.tenant_id,d.assigned_employee_id)=(m.tenant_id,m.user_id)
                       WHERE d.assigned_employee_id=%s AND d.active AND m.active
                       ORDER BY d.created_at DESC LIMIT 100""", (ctx.user.id,))
        return {"items": cur.fetchall()}
