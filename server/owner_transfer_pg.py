"""One-time device replacement for an existing phone owner."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from .db_pg import set_tenant_context
from .identity import sha256_hex, verify_device_signature
from .identity_pg import lock_owner_access
from .owner_phone import TOKEN_SECONDS, PhoneAuth, PrivateInputRoute, owner_device_pem

transfer_router = APIRouter(prefix="/api/auth/owner", route_class=PrivateInputRoute)
_SIGNATURE = dict(min_length=1, max_length=800)


class TransferStart(BaseModel):
    requestId: UUID
    deviceId: UUID
    publicKey: str = Field(min_length=256, max_length=1000)
    signature: str = Field(**_SIGNATURE)
    recoveryCode: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{43}$")


class TransferApproval(BaseModel):
    tenantId: UUID
    signature: str = Field(**_SIGNATURE)


class TransferRedeem(BaseModel):
    signature: str = Field(**_SIGNATURE)


def _current_owner(cur, tenant, user):
    set_tenant_context(cur.connection, tenant_id=str(tenant), user_id=str(user))
    cur.execute("SELECT owner_auth.lock_transfer_owner(%s,%s) AS allowed", (tenant, user))
    return cur.fetchone()["allowed"]


def _transfer(cur, transfer_id):
    cur.execute("SELECT * FROM owner_auth.owner_transfers WHERE id=%s FOR UPDATE", (transfer_id,))
    row = cur.fetchone()
    if not row or row["expires_at"] <= datetime.now(timezone.utc):
        raise HTTPException(404, "La solicitud venció o no está disponible.")
    return row


def _credential(cur, user):
    cur.execute("SELECT device_id FROM owner_auth.credentials WHERE user_id=%s FOR UPDATE", (user,))
    row = cur.fetchone()
    return row["device_id"] if row else None


@transfer_router.post("/transfer/start")
def start_transfer(body: TransferStart, request: Request, response: Response):
    key = owner_device_pem(body.publicKey)
    evidence_hash = sha256_hex(body.recoveryCode) if body.recoveryCode else ""
    payload = f"abarpay-owner-transfer-start:{body.requestId}:{body.deviceId}:{evidence_hash}"
    if not verify_device_signature(key, payload, body.signature):
        raise HTTPException(403, "No se pudo verificar el celular nuevo.")
    auth = request.app.state.owner_phone
    with auth.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('owner-transfer-quota'))")
        cur.execute("""SELECT count(*) AS total, count(*) FILTER (WHERE new_device_id=%s) AS device
                       FROM owner_auth.owner_transfers WHERE created_at>now()-interval '15 minutes'""",
                    (body.deviceId,))
        quota = cur.fetchone()
        cur.execute("SELECT 1 FROM owner_auth.device_history WHERE device_id=%s", (body.deviceId,))
        if cur.fetchone():
            raise HTTPException(409, "Inicia el traslado desde el celular nuevo.")
        cur.execute("SELECT * FROM owner_auth.owner_transfers WHERE id=%s", (body.requestId,))
        prior = cur.fetchone()
        if prior:
            if (prior["new_device_id"] != body.deviceId or prior["new_public_key"] != key
                    or prior["assisted"] != bool(evidence_hash)
                    or prior["expires_at"] <= datetime.now(timezone.utc)):
                raise HTTPException(409, "Genera una nueva solicitud.")
        else:
            if quota["total"] >= 120 or quota["device"] >= 5:
                raise HTTPException(429, "Espera antes de iniciar otra solicitud.")
            user = old = None
            if evidence_hash:
                cur.execute("""SELECT e.user_id,c.device_id FROM owner_auth.enrollment_evidence e
                               JOIN owner_auth.credentials c USING (user_id) WHERE e.recovery_hash=%s""",
                            (evidence_hash,))
                found = cur.fetchone()
                if not found:
                    raise HTTPException(403, "No se pudo verificar el código guardado al vincular tu celular.")
                user, old = found["user_id"], found["device_id"]
            cur.execute("""INSERT INTO owner_auth.owner_transfers
                       (id,new_device_id,new_public_key,user_id,old_device_id,assisted,expires_at)
                       VALUES (%s,%s,%s,%s,%s,%s,now() + %s * interval '1 minute')""",
                        (body.requestId, body.deviceId, key, user, old, bool(evidence_hash),
                         1440 if evidence_hash else 15))
            cur.execute("""DELETE FROM owner_auth.owner_transfers
                           WHERE created_at < now()-interval '30 days' AND NOT assisted""")
    response.headers["Cache-Control"] = "no-store"
    return {"requestId": body.requestId}


@transfer_router.post("/transfer/{transfer_id}/approve")
def approve_transfer(
    transfer_id: UUID, body: TransferApproval, request: Request,
    authorization: Annotated[str | None, Header()] = None,
):
    scheme, _, token = (authorization or "").partition(" ")
    auth = request.app.state.owner_phone
    identity = auth.identity(token) if scheme.lower() == "bearer" else None
    if not identity:
        raise HTTPException(401, "Entra con tu celular vinculado.")
    with auth.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        lock_owner_access(conn, identity.user_id)
        if not _current_owner(cur, body.tenantId, identity.user_id):
            raise HTTPException(403, "Solo el dueño puede aprobar el traslado.")
        device = _credential(cur, identity.user_id)
        if str(device) != identity.device_id:
            raise HTTPException(401, "El celular anterior ya no está vinculado.")
        cur.execute("""SELECT 1 FROM owner_auth.mobile_sessions
                       WHERE token_hash=%s AND device_id=%s AND expires_at>now()""",
                    (sha256_hex(token), device))
        if not cur.fetchone():
            raise HTTPException(401, "Entra con tu celular vinculado.")
        key = auth._device_key(cur, device)
        payload = f"abarpay-owner-transfer-approve:{transfer_id}:{body.tenantId}"
        if not key or not verify_device_signature(key, payload, body.signature):
            raise HTTPException(403, "No se pudo verificar la aprobación del celular.")
        row = _transfer(cur, transfer_id)
        if row["assisted"] or row["consumed_at"] or row["new_device_id"] == device:
            raise HTTPException(409, "Esta solicitud no permite el traslado.")
        if row["user_id"]:
            if str(row["user_id"]) != identity.user_id or row["tenant_id"] != body.tenantId:
                raise HTTPException(409, "Esta solicitud ya tiene una aprobación.")
            return {"status": "approved"}
        cur.execute("""UPDATE owner_auth.owner_transfers
                       SET user_id=%s,old_device_id=%s,tenant_id=%s,
                           approved_until=least(expires_at,now()+interval '10 minutes')
                       WHERE id=%s""", (identity.user_id, device, body.tenantId, transfer_id))
    return {"status": "approved"}


def review_recovery(conn, tenant_id, transfer_id, staff_id, action, reason):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT user_id FROM owner_auth.owner_transfers WHERE id=%s AND assisted", (transfer_id,))
        initial = cur.fetchone()
        if not initial:
            raise HTTPException(404, "No hay una solicitud de recuperación para este negocio.")
        user = initial["user_id"]
        lock_owner_access(conn, str(user))
        if not _current_owner(cur, tenant_id, user):
            raise HTTPException(404, "No hay una solicitud de recuperación para este negocio.")
        row = _transfer(cur, transfer_id)
        if row["tenant_id"] not in (None, tenant_id):
            raise HTTPException(404, "No hay una solicitud de recuperación para este negocio.")
        if row["consumed_at"] or _credential(cur, user) != row["old_device_id"]:
            raise HTTPException(409, "La vinculación cambió. Pide otra solicitud.")
        cur.execute("SELECT 1 FROM owner_auth.enrollment_evidence WHERE user_id=%s", (user,))
        if not cur.fetchone():
            raise HTTPException(409, "No hay evidencia verificada al vincular el celular.")
        if action == "verify":
            if row["verified_by"] == staff_id:
                return {"status": "verified"}
            if row["verified_by"]:
                raise HTTPException(409, "La evidencia ya fue revisada.")
            cur.execute("""UPDATE owner_auth.owner_transfers SET tenant_id=%s,verified_by=%s WHERE id=%s""",
                        (tenant_id, staff_id, transfer_id))
            status = "verified"
        else:
            if not row["verified_by"] or row["verified_by"] == staff_id:
                raise HTTPException(409, "La autorización requiere a otra persona del equipo.")
            if row["approved_by"] == staff_id:
                return {"status": "approved"}
            if row["approved_by"]:
                raise HTTPException(409, "La solicitud ya fue aprobada.")
            cur.execute("""UPDATE owner_auth.owner_transfers SET approved_by=%s,
                           approved_until=least(expires_at,now()+interval '10 minutes') WHERE id=%s""",
                        (staff_id, transfer_id))
            status = "approved"
        cur.execute("""INSERT INTO owner_auth.management_audit (staff_id,tenant_id,action,reason)
                       VALUES (%s,%s,%s,%s)""",
                    (staff_id, tenant_id, f"owner_recovery_{status}", f"{transfer_id} · {reason}"))
        return {"status": status}


@transfer_router.post("/transfer/{transfer_id}/redeem")
def redeem_transfer(transfer_id: UUID, body: TransferRedeem, request: Request, response: Response):
    auth: PhoneAuth = request.app.state.owner_phone
    with auth.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT user_id,new_public_key FROM owner_auth.owner_transfers WHERE id=%s", (transfer_id,))
        initial = cur.fetchone()
        if not initial or not verify_device_signature(
            initial["new_public_key"], f"abarpay-owner-transfer-redeem:{transfer_id}", body.signature,
        ):
            raise HTTPException(404, "La solicitud no está disponible en este celular.")
        user = initial["user_id"]
        if user is None:
            raise HTTPException(409, "La solicitud aún espera aprobación.")
        lock_owner_access(conn, str(user))
        row = _transfer(cur, transfer_id)
        old, new = row["old_device_id"], row["new_device_id"]
        if row["consumed_at"]:
            raise HTTPException(409, "La solicitud ya se usó. Entra con el celular nuevo.")
        if not row["approved_until"] or row["approved_until"] <= datetime.now(timezone.utc):
            raise HTTPException(409, "La aprobación está pendiente o venció.")
        if not _current_owner(cur, row["tenant_id"], user) or _credential(cur, user) != old:
            raise HTTPException(409, "La vinculación cambió. Pide otra solicitud.")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext('owner-device'))", (str(new),))
        cur.execute("SELECT 1 FROM owner_auth.device_history WHERE device_id=%s", (new,))
        if cur.fetchone():
            raise HTTPException(409, "Este celular ya se vinculó a una cuenta.")
        cur.execute("DELETE FROM owner_auth.mobile_sessions WHERE device_id=%s", (old,))
        cur.execute("SELECT public.delete_device(%s,%s)", (user, str(old)))
        cur.execute("SELECT public.revoke_sessions_for_user(%s)", (user,))
        cur.execute("SELECT owner_auth.revoke_browser_approvals(%s,%s)", (user, old))
        cur.execute("UPDATE owner_auth.credentials SET device_id=%s WHERE user_id=%s", (new, user))
        cur.execute("SELECT public.save_device(%s,%s,%s,'Abarpay',now(),now())",
                    (user, str(new), row["new_public_key"]))
        cur.execute("UPDATE owner_auth.owner_transfers SET consumed_at=now() WHERE id=%s", (transfer_id,))
        token = auth._issue(cur, new)
    response.headers["Cache-Control"] = "no-store"
    return {"accessToken": token, "expiresIn": TOKEN_SECONDS}
