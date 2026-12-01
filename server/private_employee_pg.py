"""Owner-issued, single-use invitations for the linked Android workspace."""

import re
import secrets
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from psycopg import errors
from pydantic import BaseModel, Field

from .auth_routes import SessionContext, require_owner
from contextlib import contextmanager

from psycopg.rows import dict_row
from .db_pg import set_tenant_context
from .identity import load_public_key, sha256_hex, verify_device_signature
from .owner_phone import PhoneAuth, PrivateInputRoute, TOKEN_SECONDS

router = APIRouter(prefix="/api/employee-enrollment", route_class=PrivateInputRoute)
TOKEN_PATTERN = r"^private_[A-Za-z0-9_-]{43}$"


@contextmanager
def transaction(request: Request, tenant: str, actor: str = ""):
    with request.app.state.pool.connection() as conn:
        set_tenant_context(conn, tenant_id=tenant, user_id=actor)
        with conn.cursor(row_factory=dict_row) as cur:
            yield cur


class EmployeeInvite(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    canSell: bool = False
    canFiado: bool = False
    canInventory: bool = False


class EmployeeRedeem(BaseModel):
    enrollmentCode: str = Field(pattern=TOKEN_PATTERN)
    deviceId: UUID
    publicKey: str = Field(min_length=256, max_length=1000)
    signature: str = Field(min_length=1, max_length=800)


def enabled(request: Request):
    if not request.app.state.private_owner_enrollment:
        raise HTTPException(404, "Las invitaciones privadas no están habilitadas.")


@router.post("/invitations", status_code=201, dependencies=[Depends(enabled)])
def create(body: EmployeeInvite, request: Request, response: Response,
           owner: SessionContext = Depends(require_owner)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Escribe el nombre de la persona.")
    token = "private_" + secrets.token_urlsafe(32)
    with transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute(
            """INSERT INTO owner_auth.employee_enrollments
               (tenant_id, created_by, code_hash, name, can_sell, can_fiado, can_inventory, expires_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,now()+interval '24 hours') RETURNING id,expires_at""",
            (owner.tenant_id, owner.user_id, sha256_hex(token), name, body.canSell, body.canFiado, body.canInventory),
        )
        row = cur.fetchone()
    response.headers["Cache-Control"] = "no-store"
    return {"id": row["id"], "token": token, "expiresAt": row["expires_at"].timestamp()}


@router.get("/invitations", dependencies=[Depends(enabled)])
def list_invitations(request: Request, owner: SessionContext = Depends(require_owner)):
    with transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute(
            """SELECT id, name, expires_at AS "expiresAt", CASE
                    WHEN accepted_at IS NOT NULL THEN 'accepted'
                    WHEN revoked_at IS NOT NULL THEN 'revoked'
                    WHEN expires_at <= now() THEN 'expired'
                    ELSE 'pending' END AS status
               FROM owner_auth.employee_enrollments ORDER BY created_at DESC, id DESC LIMIT 50"""
        )
        return {"items": cur.fetchall()}


@router.delete("/invitations/{invite_id}", dependencies=[Depends(enabled)])
def revoke(invite_id: UUID, request: Request, owner: SessionContext = Depends(require_owner)):
    with transaction(request, owner.tenant_id, owner.user_id) as cur:
        cur.execute(
            """UPDATE owner_auth.employee_enrollments SET revoked_at = now()
               WHERE id = %s AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > now() RETURNING id""",
            (invite_id,),
        )
        if cur.fetchone() is None:
            raise HTTPException(404, "Invitación pendiente no encontrada.")
    return {"ok": True}


@router.post("/preview", dependencies=[Depends(enabled)])
def preview(body: dict[str, str], request: Request, response: Response):
    code = body.get("enrollmentCode", "")
    if not re.fullmatch(TOKEN_PATTERN, code):
        raise HTTPException(404, "Invitación no disponible.")
    with transaction(request, "", "") as cur:
        cur.execute(
            """SELECT t.name AS "tenantName", i.can_sell AS "canSell",
                      i.can_fiado AS "canFiado", i.can_inventory AS "canInventory"
               FROM owner_auth.lock_employee_enrollment(%s) i
               JOIN tenants t ON t.id=i.tenant_id AND t.status='active'
               WHERE i.revoked_at IS NULL AND (i.expires_at > now() OR i.accepted_at IS NOT NULL)""",
            (sha256_hex(code),),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Invitación no disponible.")
    response.headers["Cache-Control"] = "no-store"
    return {**row, "private": True}


@router.post("/redeem", dependencies=[Depends(enabled)])
def redeem(body: EmployeeRedeem, request: Request, response: Response):
    digest = sha256_hex(body.enrollmentCode)
    invalid = HTTPException(401, "La invitación venció o no es válida.")
    key = load_public_key(body.publicKey)
    if not isinstance(key, RSAPublicKey) or key.key_size not in (2048, 3072, 4096):
        raise invalid
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    if not verify_device_signature(pem, f"abarpay-employee-private:{body.deviceId}:{digest}", body.signature):
        raise invalid
    auth: PhoneAuth = request.app.state.owner_phone
    with transaction(request, "") as cur:
        cur.execute(
            """SELECT i.* FROM owner_auth.lock_employee_enrollment(%s) i
               JOIN tenants t ON t.id=i.tenant_id AND t.status='active'
               WHERE i.revoked_at IS NULL AND (i.expires_at > now() OR i.accepted_by IS NOT NULL)""", (digest,),
        )
        row = cur.fetchone()
        if row is None:
            raise invalid
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext('owner-device'))", (str(body.deviceId),))
        user = row["accepted_by"]
        if user is not None:
            cur.execute("SELECT user_id FROM owner_auth.credentials WHERE device_id = %s", (body.deviceId,))
            bound = cur.fetchone()
            if bound is None or bound["user_id"] != row["accepted_by"] or auth._device_key(cur, body.deviceId) != pem:
                raise invalid
        else:
            cur.execute("SELECT id FROM public.create_user('phone', %s, '', %s)", (str(uuid4()), row["name"]))
            user = cur.fetchone()["id"]
            cur.execute(
                """INSERT INTO owner_auth.credentials (phone,user_id,device_id)
                   VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING user_id""",
                (f"private:{user}", user, body.deviceId),
            )
            if cur.fetchone() is None:
                raise HTTPException(409, "Este dispositivo ya está vinculado.")
            set_tenant_context(cur.connection, tenant_id=str(row["tenant_id"]), user_id=str(row["created_by"]))
            try:
                cur.execute(
                    "SELECT public.manage_membership(%s,%s,'employee',%s,%s,%s,true)",
                    (row["tenant_id"], user, row["can_sell"], row["can_fiado"], row["can_inventory"]),
                )
            except errors.InsufficientPrivilege:
                raise invalid from None
            cur.execute("SELECT public.save_device(%s,%s,%s,'Abarpay',now(),now())", (user, str(body.deviceId), pem))
            cur.execute(
                "UPDATE owner_auth.employee_enrollments SET accepted_at=now(), accepted_by=%s WHERE id=%s",
                (user, row["id"]),
            )
        set_tenant_context(cur.connection, tenant_id=str(row["tenant_id"]), user_id=str(user))
        cur.execute("SELECT 1 FROM memberships WHERE tenant_id=%s AND user_id=%s AND active",
                    (row["tenant_id"], user))
        if cur.fetchone() is None:
            raise invalid
        token = auth._issue(cur, body.deviceId)
    response.headers["Cache-Control"] = "no-store"
    return {"accessToken": token, "expiresIn": TOKEN_SECONDS}


def enrollment_page():
    return FileResponse(Path(__file__).parent / "static" / "employee-enrollment.html",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
