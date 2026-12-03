"""PostgreSQL acceptance for phone-bound employee invitations and grants.

The module starts an isolated PostgreSQL cluster and drives the production app
through the same phone enrollment, QR session and bearer contracts used by the
owner console and mobile clients. SMS delivery is simulated in-process.
"""

from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass
from pathlib import Path

import phonenumbers
import psycopg
import pytest
from fastapi.testclient import TestClient

from server.owner_phone import PhoneSettings
from server.runtime import create_production_app
from server.tests.test_runtime_pg import (
    INITDB,
    NL,
    PG_CTL,
    _make_device_key,
    _prod_env,
    _provision_service_role,
    _start_cluster,
    _stop_cluster,
    parse_qr,
    sign_device,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Runtime:
    app: object
    client: TestClient
    inbox: list[tuple[str, str]]
    admin_dsn: str


@dataclass(frozen=True)
class PhoneIdentity:
    phone: str
    e164: str
    auth: dict[str, str]
    device_id: str
    private_key: str
    public_key: str


@dataclass(frozen=True)
class PhoneSetup:
    phone: str
    e164: str
    device_id: str
    private_key: str
    public_key: str


@dataclass(frozen=True)
class OwnerWorkspace:
    client: TestClient
    identity: PhoneIdentity
    user_id: str
    tenant_id: str
    tenant_name: str
    csrf: str


def _apply_all_migrations(dsn: str) -> None:
    """Apply every migration present when the focused test starts."""

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cursor:
            for path in sorted((REPO_ROOT / "migrations").glob("*.sql")):
                cursor.execute(path.read_text(encoding="utf-8"))


def _new_mexican_mobile() -> str:
    for _ in range(100):
        national = "55" + f"{secrets.randbelow(90_000_000) + 10_000_000:08d}"
        number = phonenumbers.parse(national, "MX")
        if phonenumbers.is_valid_number_for_region(number, "MX"):
            return national
    raise AssertionError("No se pudo generar un celular mexicano válido")


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    if not INITDB or not PG_CTL:
        pytest.skip("initdb/pg_ctl not available")

    cluster = _start_cluster(tmp_path_factory.mktemp("employee-phone-pg"))
    try:
        _apply_all_migrations(cluster["superuser_dsn"])
        _provision_service_role(cluster["superuser_dsn"])
        inbox: list[tuple[str, str]] = []
        app = create_production_app(
            env={**_prod_env(cluster["service_dsn"]), "SECURE_COOKIES": "false",
                 "ABARPAY_INVENTORY_V2": "1", "ABARPAY_INVENTORY_RECEIVING": "1"},
            phone_settings=PhoneSettings(
                secrets.token_bytes(32),
                lambda number, code: inbox.append((number, code)),
            ),
        )
        with TestClient(app) as client:
            yield Runtime(
                app=app,
                client=client,
                inbox=inbox,
                admin_dsn=cluster["superuser_dsn"],
            )
    finally:
        _stop_cluster(cluster)


def _new_phone_setup() -> PhoneSetup:
    phone = _new_mexican_mobile()
    e164 = phonenumbers.format_number(
        phonenumbers.parse(phone, "MX"),
        phonenumbers.PhoneNumberFormat.E164,
    )
    private_key, public_key = _make_device_key()
    return PhoneSetup(
        phone=phone,
        e164=e164,
        device_id=str(uuid.uuid4()),
        private_key=private_key,
        public_key=public_key,
    )


def _start_phone(
    runtime: Runtime,
    setup: PhoneSetup,
    *,
    invite_token: str | None = None,
):
    payload = {
        "phone": setup.phone,
        "deviceId": setup.device_id,
        "publicKey": setup.public_key,
    }
    if invite_token is not None:
        payload["inviteToken"] = invite_token
    return runtime.client.post("/api/auth/owner/phone/start", json=payload)


def _enroll_phone(
    runtime: Runtime,
    *,
    setup: PhoneSetup | None = None,
    invite_token: str | None = None,
) -> PhoneIdentity:
    setup = setup or _new_phone_setup()
    before = len(runtime.inbox)

    started = _start_phone(runtime, setup, invite_token=invite_token)
    assert started.status_code == 200, started.text
    assert len(runtime.inbox) == before + 1
    sent_to, code = runtime.inbox[-1]
    assert sent_to == setup.e164

    challenge = started.json()["challengeId"]
    verified = runtime.client.post(
        "/api/auth/owner/phone/verify",
        json={
            "challengeId": challenge,
            "signature": sign_device(
                setup.private_key, f"abarpay-owner-enroll:{challenge}"
            ),
            "code": code,
        },
    )
    assert verified.status_code == 200, verified.text
    return PhoneIdentity(
        phone=setup.phone,
        e164=setup.e164,
        auth={"Authorization": "Bearer " + verified.json()["accessToken"]},
        device_id=setup.device_id,
        private_key=setup.private_key,
        public_key=setup.public_key,
    )


def _signup_owner(runtime: Runtime, *, store_name: str) -> OwnerWorkspace:
    identity = _enroll_phone(runtime)
    client = TestClient(runtime.app)
    signed_up = client.post(
        "/api/signup",
        headers=identity.auth,
        json={"name": "Dueño " + store_name, "storeName": store_name},
    )
    assert signed_up.status_code == 200, signed_up.text
    body = signed_up.json()
    tenant_id = body["tenant"]["id"]

    challenge = client.post(
        "/api/auth/challenge", json={"intent": "browser_login"}
    )
    assert challenge.status_code == 200, challenge.text
    qr = parse_qr(challenge.json()["qr"])
    payload = NL.join(
        [
            qr["id"],
            qr["nonce"],
            str(qr["exp"]),
            qr["intent"],
            tenant_id,
        ]
    )
    approved = client.post(
        f"/api/auth/challenge/{qr['id']}/approve",
        headers=identity.auth,
        json={
            "deviceId": identity.device_id,
            "tenantId": tenant_id,
            "code": qr["code"],
            "deviceSignature": sign_device(identity.private_key, payload),
        },
    )
    assert approved.status_code == 200, approved.text
    exchanged = client.post(f"/api/auth/challenge/{qr['id']}/exchange")
    assert exchanged.status_code == 200, exchanged.text

    return OwnerWorkspace(
        client=client,
        identity=identity,
        user_id=body["user"]["id"],
        tenant_id=tenant_id,
        tenant_name=store_name,
        csrf=exchanged.json()["csrfToken"],
    )


def _owner_headers(owner: OwnerWorkspace) -> dict[str, str]:
    return {"X-CSRF-Token": owner.csrf}


def _create_invite(
    owner: OwnerWorkspace,
    phone: str,
    *,
    can_sell: bool,
    can_fiado: bool,
    can_inventory: bool,
) -> dict:
    response = owner.client.post(
        "/api/tenant/members/invite",
        headers=_owner_headers(owner),
        json={
            "phone": phone,
            "canSell": can_sell,
            "canFiado": can_fiado,
            "canInventory": can_inventory,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token"]
    assert f"/invite/{body['token']}" in body["url"]
    assert body["expiresAt"]
    return body


def _accept_invite(
    client: TestClient,
    token: str,
    identity: PhoneIdentity,
    *,
    name: str,
):
    return client.post(
        f"/api/tenant/members/invites/{token}/accept",
        headers=identity.auth,
        json={"name": name},
    )


def _membership_row(runtime: Runtime, tenant_id: str, user_id: str):
    with psycopg.connect(runtime.admin_dsn) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT role, can_sell, can_fiado, can_inventory, active
                   FROM memberships
                   WHERE tenant_id = %s::uuid AND user_id = %s::uuid""",
                (tenant_id, user_id),
            )
            rows = cursor.fetchall()
    assert len(rows) == 1
    return rows[0]


def _create_product(owner: OwnerWorkspace, name: str, price_cents: int = 2500) -> dict:
    response = owner.client.post(
        "/api/catalog",
        headers=_owner_headers(owner),
        json={
            "name": name,
            "unit": "pieza",
            "priceCents": price_cents,
            "stockMilli": 5000,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_customer(owner: OwnerWorkspace, name: str) -> dict:
    response = owner.client.post(
        "/api/owner/fiado/customers",
        headers={
            **_owner_headers(owner),
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={"name": name},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _patch_member(owner: OwnerWorkspace, user_id: str, body: dict) -> dict:
    response = owner.client.patch(
        f"/api/tenant/members/{user_id}",
        headers=_owner_headers(owner),
        json=body,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _cash_catalog(client: TestClient, identity: PhoneIdentity, tenant_id: str):
    return client.get(
        f"/api/owner/pos/{tenant_id}/catalog", headers=identity.auth
    )


def _cash_sale(
    client: TestClient,
    identity: PhoneIdentity,
    tenant_id: str,
    product_id: str,
):
    return client.post(
        f"/api/owner/pos/{tenant_id}/sales",
        headers={**identity.auth, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "items": [{"productId": product_id, "qtyMilli": 1000}],
            "cashReceivedCents": 2500,
            "expectedTotalCents": 2500,
        },
    )


def _employee_inventory(client: TestClient, identity: PhoneIdentity, tenant_id: str):
    return client.get(f"/api/employee/{tenant_id}/inventory", headers=identity.auth)


def _employee_fiado(client: TestClient, identity: PhoneIdentity, tenant_id: str):
    return client.get(
        f"/api/employee/{tenant_id}/fiado/customers", headers=identity.auth
    )


def test_phone_invite_is_previewed_bound_and_retry_safe(runtime: Runtime):
    owner = _signup_owner(runtime, store_name="Tienda invitación " + uuid.uuid4().hex[:6])
    intended_employee = _new_phone_setup()
    wrong_phone = _enroll_phone(runtime)
    employee_client = TestClient(runtime.app)

    invite = _create_invite(
        owner,
        intended_employee.phone,
        can_sell=True,
        can_fiado=False,
        can_inventory=True,
    )
    replacement = _create_invite(
        owner,
        intended_employee.phone,
        can_sell=False,
        can_fiado=True,
        can_inventory=False,
    )
    assert employee_client.get(f"/api/tenant/members/invites/{invite['token']}").status_code == 404
    invite = replacement
    landing = employee_client.get(f"/invite/{invite['token']}")
    assert landing.status_code == 200
    assert landing.headers["Referrer-Policy"] == "no-referrer"
    assert f"abarpay://equipo/{invite['token']}" in landing.text

    inbox_before_mismatch = len(runtime.inbox)
    mismatched_start = _start_phone(
        runtime,
        _new_phone_setup(),
        invite_token=invite["token"],
    )
    assert mismatched_start.status_code == 403, mismatched_start.text
    assert len(runtime.inbox) == inbox_before_mismatch

    employee = _enroll_phone(
        runtime,
        setup=intended_employee,
        invite_token=invite["token"],
    )

    preview = owner.client.get(
        f"/api/tenant/members/invites/{invite['token']}"
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["tenantName"] == owner.tenant_name
    assert preview_body["canSell"] is False
    assert preview_body["canFiado"] is True
    assert preview_body["canInventory"] is False
    preview_text = json.dumps(preview_body, ensure_ascii=False)
    assert employee.e164 not in preview_text
    assert employee.phone not in preview_text

    # The owner's QR session cannot consume a phone-bound invitation.
    qr_accept = owner.client.post(
        f"/api/tenant/members/invites/{invite['token']}/accept",
        json={"name": "Dueño por QR"},
    )
    assert qr_accept.status_code in {401, 403}, qr_accept.text
    assert employee_client.get(
        "/api/me/memberships", headers=employee.auth
    ).json()["items"] == []

    wrong = _accept_invite(
        employee_client,
        invite["token"],
        wrong_phone,
        name="Persona equivocada",
    )
    assert wrong.status_code in {403, 409}, wrong.text
    assert employee_client.get(
        "/api/me/memberships", headers=wrong_phone.auth
    ).json()["items"] == []
    assert owner.client.get(
        f"/api/tenant/members/invites/{invite['token']}"
    ).status_code == 200

    accepted = _accept_invite(
        employee_client,
        invite["token"],
        employee,
        name="Empleada verificada",
    )
    assert accepted.status_code == 200, accepted.text
    membership = accepted.json()
    assert str(uuid.UUID(membership["userId"])) == membership["userId"]
    assert membership["tenantId"] == owner.tenant_id
    assert membership["role"] == "employee"
    assert membership["canSell"] is False
    assert membership["canFiado"] is True
    assert membership["canInventory"] is False
    assert membership["active"] is True
    assert membership["name"] == "Empleada verificada"
    employee_user_id = membership["userId"]

    retry = _accept_invite(
        employee_client,
        invite["token"],
        employee,
        name="Empleada verificada",
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["userId"] == employee_user_id
    assert retry.json()["canSell"] is False
    assert retry.json()["canFiado"] is True
    assert retry.json()["canInventory"] is False

    row = _membership_row(runtime, owner.tenant_id, employee_user_id)
    assert row == ("employee", False, True, False, True)

    memberships = employee_client.get(
        "/api/me/memberships", headers=employee.auth
    ).json()["items"]
    assert len(memberships) == 1
    assert memberships[0]["tenantId"] == owner.tenant_id
    assert memberships[0]["canSell"] is False
    assert memberships[0]["canFiado"] is True
    assert memberships[0]["canInventory"] is False

    still_wrong = _accept_invite(
        employee_client,
        invite["token"],
        wrong_phone,
        name="Persona equivocada",
    )
    assert still_wrong.status_code in {403, 409}, still_wrong.text


def test_live_employee_grants_cash_inventory_fiado_and_revocation(runtime: Runtime):
    suffix = uuid.uuid4().hex[:6]
    owner_a = _signup_owner(runtime, store_name="Tienda permisos " + suffix)
    owner_b = _signup_owner(runtime, store_name="Tienda ajena " + suffix)
    employee = _enroll_phone(runtime)
    employee_client = TestClient(runtime.app)

    invite = _create_invite(
        owner_a,
        employee.phone,
        can_sell=False,
        can_fiado=False,
        can_inventory=False,
    )
    accepted = _accept_invite(
        employee_client, invite["token"], employee, name="Empleado permisos"
    )
    assert accepted.status_code == 200, accepted.text
    employee_user_id = accepted.json()["userId"]

    product_a = _create_product(owner_a, "Producto permitido " + suffix)
    product_b = _create_product(owner_b, "Producto ajeno " + suffix)
    customer_a = _create_customer(owner_a, "Cliente permitido " + suffix)

    assert _cash_catalog(employee_client, employee, owner_a.tenant_id).status_code == 403
    assert _cash_sale(
        employee_client, employee, owner_a.tenant_id, product_a["id"]
    ).status_code == 403
    assert _employee_inventory(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 403
    assert employee_client.post(
        f"/api/employee/{owner_a.tenant_id}/inventory/{product_a['id']}/adjust",
        headers={**employee.auth, "Idempotency-Key": str(uuid.uuid4())},
        json={"stockMilli": 6000, "expectedStockMilli": 5000, "reason": "Conteo"},
    ).status_code == 403
    assert _employee_fiado(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 403
    assert employee_client.get(
        f"/api/employee/{owner_a.tenant_id}/fiado/customers/{customer_a['id']}",
        headers=employee.auth,
    ).status_code == 403

    # Owner-only surfaces stay forbidden even when the employee gains flags.
    assert employee_client.get(
        "/api/owner/inventory", headers=employee.auth
    ).status_code in {401, 403}
    assert employee_client.get(
        "/api/owner/fiado/customers", headers=employee.auth
    ).status_code in {401, 403}
    assert employee_client.post(
        "/api/tenant/members/invite",
        headers=employee.auth,
        json={"phone": _new_mexican_mobile()},
    ).status_code in {401, 403}

    granted = _patch_member(
        owner_a,
        employee_user_id,
        {"canSell": True, "canFiado": True, "canInventory": True},
    )
    assert (granted["canSell"], granted["canFiado"], granted["canInventory"]) == (
        True,
        True,
        True,
    )

    browser = TestClient(runtime.app)
    for intent, approval_status, exchange_status in (
        ("browser_login", 403, 409),
        ("device_link", 200, 403),
    ):
        challenge = browser.post("/api/auth/challenge", json={"intent": intent})
        assert challenge.status_code == 200
        qr = parse_qr(challenge.json()["qr"])
        payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], owner_a.tenant_id])
        approved = browser.post(
            f"/api/auth/challenge/{qr['id']}/approve",
            headers=employee.auth,
            json={
                "deviceId": employee.device_id,
                "tenantId": owner_a.tenant_id,
                "code": qr["code"],
                "deviceSignature": sign_device(employee.private_key, payload),
            },
        )
        assert approved.status_code == approval_status
        exchanged = browser.post(f"/api/auth/challenge/{qr['id']}/exchange")
        assert exchanged.status_code == exchange_status
        assert browser.get("/api/tenant").status_code == 401

    # Replaying an accepted invitation returns the newer owner grants.
    replay = _accept_invite(
        employee_client, invite["token"], employee, name="Empleado permisos"
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["userId"] == employee_user_id
    assert (
        replay.json()["canSell"],
        replay.json()["canFiado"],
        replay.json()["canInventory"],
    ) == (True, True, True)
    assert _membership_row(runtime, owner_a.tenant_id, employee_user_id) == (
        "employee",
        True,
        True,
        True,
        True,
    )

    catalog = _cash_catalog(employee_client, employee, owner_a.tenant_id)
    assert catalog.status_code == 200, catalog.text
    assert product_a["id"] in {item["id"] for item in catalog.json()["items"]}
    sale = _cash_sale(
        employee_client, employee, owner_a.tenant_id, product_a["id"]
    )
    assert sale.status_code == 200, sale.text
    assert sale.json()["employeeId"] == employee_user_id
    assert sale.json()["totalCents"] == 2500

    inventory = _employee_inventory(employee_client, employee, owner_a.tenant_id)
    assert inventory.status_code == 200, inventory.text
    current = next(
        item for item in inventory.json()["items"] if item["id"] == product_a["id"]
    )
    assert current["stockMilli"] == 4000
    adjusted = employee_client.post(
        f"/api/employee/{owner_a.tenant_id}/inventory/{product_a['id']}/adjust",
        headers={**employee.auth, "Idempotency-Key": str(uuid.uuid4())},
        json={"stockMilli": 6100, "expectedStockMilli": 4000, "reason": "Conteo"},
    )
    assert adjusted.status_code == 200, adjusted.text
    assert adjusted.json()["stockMilli"] == 6100

    customers = _employee_fiado(employee_client, employee, owner_a.tenant_id)
    assert customers.status_code == 200, customers.text
    assert customer_a["id"] in {item["id"] for item in customers.json()["items"]}
    detail = employee_client.get(
        f"/api/employee/{owner_a.tenant_id}/fiado/customers/{customer_a['id']}",
        headers=employee.auth,
    )
    assert detail.status_code == 200, detail.text
    entry = employee_client.post(
        f"/api/employee/{owner_a.tenant_id}/fiado/customers/{customer_a['id']}/entries",
        headers={**employee.auth, "Idempotency-Key": str(uuid.uuid4())},
        json={"kind": "charge", "amountCents": 1500, "note": "Venta fiada"},
    )
    assert entry.status_code == 200, entry.text

    # A valid membership in A cannot read or write B through tenant paths.
    assert _cash_catalog(
        employee_client, employee, owner_b.tenant_id
    ).status_code in {403, 404}
    assert _cash_sale(
        employee_client, employee, owner_b.tenant_id, product_b["id"]
    ).status_code in {403, 404}
    assert _employee_inventory(
        employee_client, employee, owner_b.tenant_id
    ).status_code in {403, 404}
    assert _employee_fiado(
        employee_client, employee, owner_b.tenant_id
    ).status_code in {403, 404}

    # Grant changes take effect on the next request without a new token.
    downgraded = _patch_member(owner_a, employee_user_id, {"canSell": False})
    assert downgraded["canSell"] is False
    assert downgraded["canFiado"] is True
    assert downgraded["canInventory"] is True
    assert _cash_catalog(employee_client, employee, owner_a.tenant_id).status_code == 403
    assert _cash_sale(
        employee_client, employee, owner_a.tenant_id, product_a["id"]
    ).status_code == 403
    assert _employee_inventory(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 200
    assert _employee_fiado(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 200

    revoked = _patch_member(owner_a, employee_user_id, {"active": False})
    assert revoked["active"] is False
    suspended_replay = _accept_invite(
        employee_client, invite["token"], employee, name="Empleado permisos"
    )
    assert suspended_replay.status_code == 200
    assert suspended_replay.json()["active"] is False
    assert employee_client.get(
        "/api/me/memberships", headers=employee.auth
    ).json()["items"] == []
    assert _cash_catalog(employee_client, employee, owner_a.tenant_id).status_code == 403
    assert _employee_inventory(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 403
    assert _employee_fiado(
        employee_client, employee, owner_a.tenant_id
    ).status_code == 403


def test_fiado_partial_cash_retry_and_transfer_settlement_in_two_businesses(runtime: Runtime):
    from concurrent.futures import ThreadPoolExecutor

    owners = [_signup_owner(runtime, store_name=f"{label} SIMULADO") for label in ("Fiado Norte", "Fiado Sur")]
    customers = [_create_customer(owner, "Cliente SIMULADO") for owner in owners]
    employee = _enroll_phone(runtime)
    invitation = _create_invite(owners[0], employee.phone, can_sell=True, can_fiado=True, can_inventory=False)
    assert _accept_invite(runtime.client, invitation["token"], employee, name="Cajero SIMULADO").status_code == 200
    actors = [employee, owners[1].identity]
    shared_cash_key = str(uuid.uuid4())

    def write(path, payload, identity, key=None):
        return runtime.client.post(path, json=payload, headers={
            **identity.auth, "Idempotency-Key": key or str(uuid.uuid4()),
        })

    for index, (owner, customer, actor) in enumerate(zip(owners, customers, actors, strict=True)):
        customer_id = customer["id"]
        tenant = owner.tenant_id
        directory = f"/api/mobile/{tenant}/fiado/customers"
        detail = f"{directory}/{customer_id}"
        entries = f"{detail}/entries"
        till = f"/api/mobile/{tenant}/till"
        web_detail = f"/api/owner/fiado/customers/{customer_id}"
        cash_cents = (index + 1) * 2500
        charge = {"kind": "charge", "amountCents": 10000, "note": "Venta fiada SIMULADA"}
        cash = {"kind": "payment", "amountCents": cash_cents, "paymentMethod": "cash", "note": "Abono SIMULADO"}
        assert runtime.client.get(directory, headers=actor.auth).json()["items"] == [
            {"id": customer_id, "name": "Cliente SIMULADO"},
        ]
        other_customer = customers[1 - index]["id"]
        assert write(f"{directory}/{other_customer}/entries", cash, actor).status_code == 404
        other_tenant = owners[1 - index].tenant_id
        assert write(f"/api/mobile/{other_tenant}/fiado/customers/{other_customer}/entries", cash, actor).status_code in {403, 404}
        assert owner.client.get(directory).status_code in {401, 403}
        assert write(entries, charge, actor).status_code == 200
        assert write(entries, {**cash, "paymentMethod": None}, actor).status_code == 422

        rejected = write(entries, cash, actor, shared_cash_key)
        assert rejected.status_code == 409
        assert runtime.client.get(detail, headers=actor.auth).json()["balanceCents"] == 10000

        opened = write(f"{till}/open", {"openingFloatCents": 1000}, actor)
        assert opened.status_code == 200, opened.text
        shift_id = opened.json()["shift"]["id"]

        # Either response may be lost. Simultaneous retries must return one entry.
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(lambda _: write(entries, cash, actor, shared_cash_key), range(2)))
        assert [reply.status_code for reply in replies] == [200, 200]
        payment = replies[0].json()
        assert replies[1].json() == payment
        assert write(entries, {**cash, "paymentMethod": "transfer"}, actor, shared_cash_key).status_code == 409

        settlement_key = str(uuid.uuid4())
        settlement = {**cash, "amountCents": 10000 - cash_cents, "paymentMethod": "transfer", "settleBalance": True}
        stale = write(entries, {**settlement, "amountCents": 10000 - cash_cents - 1}, actor)
        assert stale.status_code == 409
        settled = write(entries, settlement, actor, settlement_key)
        assert settled.status_code == 200, settled.text
        assert write(entries, settlement, actor, settlement_key).json() == settled.json()

        counted = write(f"{till}/shifts/{shift_id}/count", {"countedCents": 1000 + cash_cents}, actor)
        assert counted.status_code == 200, counted.text
        assert write(entries, cash, actor, shared_cash_key).json() == payment
        assert write(f"{till}/shifts/{shift_id}/deliver", {}, actor).status_code == 200
        history = owner.client.get(web_detail).json()
        assert history["balanceCents"] == 0
        assert [(item["kind"], item["paymentMethod"], item["amountCents"]) for item in history["items"]] == [
            ("payment", "transfer", 10000 - cash_cents), ("payment", "cash", cash_cents), ("charge", None, 10000),
        ]
        summary = owner.client.get("/api/owner/till").json()["items"]
        shift = next(item for item in summary if item["id"] == shift_id)
        assert shift["expectedCents"] == 1000 + cash_cents
        assert shift["varianceCents"] == 0
        result = owner.client.get(f"/api/owner/till/shifts/{shift_id}/movements").json()
        assert [(move["kind"], move["tender"], move["amountCents"], move["fiadoEntryId"]) for move in result["items"]] == [
            ("in", "cash", cash_cents, payment["id"]),
        ]
        wrong_owner = owners[1 - index]
        assert wrong_owner.client.get(f"/api/owner/till/shifts/{shift_id}/movements").status_code == 404


def test_fiado_credit_due_dates_owner_approval_and_gratis_export_in_two_businesses(runtime: Runtime):
    import csv
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta
    from io import StringIO
    from zoneinfo import ZoneInfo

    owners = [_signup_owner(runtime, store_name=f"Crédito {label} SIMULADO") for label in ("Norte", "Sur")]
    customers = [_create_customer(owner, f"Persona {index} SIMULADA") for index, owner in enumerate(owners)]
    employee = _enroll_phone(runtime)
    for owner in owners:
        invitation = _create_invite(owner, employee.phone, can_sell=False, can_fiado=True, can_inventory=False)
        assert _accept_invite(runtime.client, invitation["token"], employee, name="Operador SIMULADO").status_code == 200

    shared_request_key = str(uuid.uuid4())
    for index, (owner, customer, zone_name) in enumerate(zip(
        owners, customers, ("America/Tijuana", "America/Mexico_City"), strict=True,
    )):
        tenant_id, customer_id = owner.tenant_id, customer["id"]
        my_path = f"/api/owner/fiado/customers/{customer_id}"
        mobile = f"/api/mobile/{tenant_id}/fiado/customers/{customer_id}"
        other_customer = customers[1 - index]["id"]
        headers = _owner_headers(owner)
        zone = ZoneInfo(zone_name)
        today = datetime.now(zone).date()
        due_days = index * 4
        limit = 5000 + 1000 * index

        with psycopg.connect(runtime.admin_dsn) as conn:
            conn.execute("UPDATE tenants SET timezone=%s WHERE id=%s", (zone_name, tenant_id))

        def send(path, data, key=None):
            return runtime.client.post(path, headers={**employee.auth, "Idempotency-Key": key or str(uuid.uuid4())}, json=data)

        terms = {"creditLimitCents": limit, "dueDays": due_days}
        assert owner.client.patch(my_path + "/credit-terms", headers=headers, json=terms).json() == terms
        assert owner.client.patch(f"/api/owner/fiado/customers/{other_customer}/credit-terms",
                                  headers=headers, json=terms).status_code == 404
        assert runtime.client.patch(my_path + "/credit-terms", headers=employee.auth, json=terms).status_code in {401, 403}
        assert owner.client.patch(my_path + "/credit-terms", headers=headers,
                                  json={**terms, "dueDays": -1}).status_code == 422
        assert owner.client.patch(my_path + "/contact", headers=headers,
                                  json={"phone": "5512345678", "remindersConsent": True}).status_code == 200

        charge = {"kind": "charge", "amountCents": 4000, "note": "Concepto privado SIMULADO"}
        first_key = str(uuid.uuid4())
        response = send(mobile + "/entries", charge, first_key)
        assert response.status_code == 200, response.text
        first = response.json()["id"]
        historical_date = (today + timedelta(days=due_days)).isoformat()
        initial = owner.client.get(my_path).json()
        assert initial["items"][0]["dueDate"] == historical_date
        assert initial["creditLimitCents"] == limit

        changed_terms = {**terms, "dueDays": 12}
        assert owner.client.patch(my_path + "/credit-terms", headers=headers, json=changed_terms).status_code == 200
        assert send(mobile + "/entries", charge, first_key).json() == {"id": first}
        assert owner.client.get(my_path).json()["items"][0]["dueDate"] == historical_date

        override_date = (today + timedelta(days=8)).isoformat()
        above_limit = {**charge, "dueDate": override_date, "amountCents": 3500}
        assert send(mobile + "/entries", above_limit).status_code == 409
        assert send(mobile + "/entries", {**charge, "dueDate": (today - timedelta(days=1)).isoformat(),
                                          "amountCents": 500}).status_code == 422
        assert send(mobile + "/override-requests", {**above_limit, "amountCents": 500}).status_code == 409
        result = send(mobile + "/override-requests", above_limit, shared_request_key)
        assert result.status_code == 200, result.text
        draft_id = result.json()["id"]
        assert send(mobile + "/override-requests", above_limit, shared_request_key).json() == result.json()
        assert send(mobile + "/override-requests", {**above_limit, "dueDate": historical_date}, shared_request_key).status_code == 409
        assert send(f"/api/mobile/{tenant_id}/fiado/customers/{other_customer}/override-requests", above_limit).status_code == 404

        pending = owner.client.get(my_path).json()
        assert pending["balanceCents"] == 4000
        assert len(pending["overrideRequests"]) == 1
        assert pending["overrideRequests"][0]["id"] == draft_id
        assert pending["overrideRequests"][0]["requester"] == "Operador SIMULADO"
        assert pending["overrideRequests"][0]["dueDate"] == override_date
        assert owner.client.get("/api/owner/fiado/portfolio?pending_override=true").json()["items"][0]["pendingOverrides"] == 1

        approval = my_path + f"/override-requests/{draft_id}/approve"
        reason = "Excepción autorizada SIMULADA"
        assert send(approval, {"reason": reason}).status_code in {401, 403}
        assert owner.client.post(approval, headers=headers, json={"reason": "  "}).status_code == 422
        assert owners[1 - index].client.post(approval, headers=_owner_headers(owners[1 - index]),
                                            json={"reason": reason}).status_code == 404
        with ThreadPoolExecutor(max_workers=2) as executor:
            approvals = list(executor.map(lambda _: owner.client.post(approval, headers=headers, json={"reason": reason}), range(2)))
        assert [item.status_code for item in approvals] == [200, 200]
        assert all(item.json() == {"id": draft_id} for item in approvals)
        assert owner.client.post(approval, headers=headers, json={"reason": "Otro motivo"}).status_code == 409

        direct = {**above_limit, "amountCents": 500, "reason": "Excepción directa SIMULADA"}
        direct_key = str(uuid.uuid4())
        direct_response = owner.client.post(my_path + "/overrides", headers={**headers, "Idempotency-Key": direct_key}, json=direct)
        assert direct_response.status_code == 200, direct_response.text
        assert owner.client.post(my_path + "/overrides", headers={**headers, "Idempotency-Key": direct_key},
                                 json=direct).json() == direct_response.json()

        assert send(mobile + "/entries", {"kind": "payment", "paymentMethod": "transfer",
                                         "amountCents": 8000, "note": "Liquidado", "settleBalance": True}).status_code == 200
        detail = owner.client.get(my_path).json()
        assert detail["balanceCents"] == 0
        assert not detail["overrideRequests"]
        applied = next(row for row in detail["items"] if row["id"] == draft_id)
        assert (applied["overrideReason"], applied["dueDate"], applied["approvedBy"]) == (
            reason, override_date, "Dueño " + owner.tenant_name,
        )
        with psycopg.connect(runtime.admin_dsn) as conn:
            assert conn.execute("""SELECT e.employee_id = d.employee_id, e.override_by = %s
                FROM fiado_entries e JOIN fiado_drafts d ON (e.tenant_id,e.override_request_id) = (d.tenant_id,d.id)
                WHERE e.id=%s""", (owner.user_id, draft_id)).fetchone() == (True, True)

        export = owner.client.get("/api/owner/fiado/export")
        assert export.status_code == 200
        assert export.headers["cache-control"] == "no-store"
        assert "fiado.csv" in export.headers["content-disposition"]
        rows = list(csv.DictReader(StringIO(export.text.lstrip("\ufeff"))))
        assert len(rows) == 4 and {row["Cliente ID"] for row in rows} == {customer_id}
        assert [row["Autorización"] for row in rows] == ["", "Sí", "Sí", ""]
        assert [row["Vencimiento"] for row in rows] == [historical_date, override_date, override_date, ""]
        signed_sum = sum(int(row["Centavos MXN"]) * (1 if row["Tipo"] == "charge" else -1) for row in rows)
        assert signed_sum == detail["balanceCents"]
        assert "5512345678" not in export.text and "Concepto privado" not in export.text and "Persona" not in export.text
        reset = {"creditLimitCents": None, "dueDays": None}
        assert owner.client.patch(my_path + "/credit-terms", headers=headers, json=reset).json() == reset
        assert owner.client.get(my_path).json()["items"] == detail["items"]
        assert runtime.client.get("/api/owner/fiado/export", headers=employee.auth).status_code in {401, 403}


def test_purchase_supplier_invoice_and_partial_deliveries_in_two_businesses(runtime: Runtime):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date

    root = "/api/owner/purchases"
    owners = [_signup_owner(runtime, store_name=f"Compras {label} SIMULADO") for label in ("Norte", "Sur")]
    products = [_create_product(owner, "Cuaderno SIMULADO")["id"] for owner in owners]
    employee = _enroll_phone(runtime)

    def post(client, path, body, auth, key=None):
        return client.post(path, json=body, headers={**auth, "Idempotency-Key": key or str(uuid.uuid4())})

    supplier_body = {"name": "Distribuidor SIMULADO", "contact": "Contacto de prueba"}
    shared_key = str(uuid.uuid4())
    suppliers = []
    orders = []
    for owner, product in zip(owners, products, strict=True):
        invitation = _create_invite(owner, employee.phone, can_inventory=True, can_sell=False, can_fiado=False)
        assert _accept_invite(runtime.client, invitation["token"], employee, name="Receptor SIMULADO").status_code == 200
        auth = _owner_headers(owner)
        supplier = post(owner.client, root + "/suppliers", supplier_body, auth, shared_key)
        assert supplier.status_code == 201, supplier.text
        assert post(owner.client, root + "/suppliers", supplier_body, auth, shared_key).json() == supplier.json()
        assert post(owner.client, root + "/suppliers", {**supplier_body, "name": " distribuidor simulado "},
                    auth).status_code == 409
        supplier_id = supplier.json()["id"]
        suppliers.append(supplier_id)
        purchase = {"supplierId": supplier_id, "lines": [
            {"productId": product, "quantityMilli": 12000, "unitCostCents": 300},
        ]}
        order = post(owner.client, root + "/orders", purchase, auth)
        assert order.status_code == 201, order.text
        orders.append(order.json()["id"])
        assert post(owner.client, root + "/orders", purchase, auth).status_code == 201
        assert len(owner.client.get(root + "/suppliers").json()["items"]) == 1
        renamed = {"name": "Distribuidor actualizado SIMULADO", "contact": "Otro contacto", "active": False}
        edited = owner.client.patch(root + "/suppliers/" + supplier_id, json=renamed, headers=auth)
        assert edited.status_code == 200, edited.text
        assert post(owner.client, root + "/orders", purchase, auth).status_code == 409
        assert owner.client.get(root + "/orders/" + orders[-1]).json()["supplier"] == supplier_body["name"]

    receipts = []
    for index, (owner, order, product) in enumerate(zip(owners, orders, products, strict=True)):
        mobile = f"/api/mobile/{owner.tenant_id}/inventory/v2"
        auth = _owner_headers(owner)
        resource = root + "/orders/" + order
        assert post(owner.client, root + "/orders", {"supplierId": suppliers[1-index], "lines": [
            {"productId": product, "quantityMilli": 1000},
        ]}, auth).status_code == 404
        assert owner.client.patch(root + "/suppliers/" + suppliers[1-index], json=supplier_body, headers=auth).status_code == 404
        assert post(owner.client, resource + "/issue", {}, auth).status_code == 200
        batch = []
        for number, qty, damage, state in ((1, 8000, 1000, "partial"), (2, 5000, 0, "received")):
            delivery = {"shipmentRef": f"Entrega {number} SIMULADO", "lines": [
                {"productId": product, "quantityMilli": qty, "damagedMilli": damage},
            ]}
            key = str(uuid.uuid4())
            intake = post(runtime.client, mobile + f"/orders/{order}/receipts", delivery, employee.auth, key)
            assert intake.status_code == 201, intake.text
            assert post(runtime.client, mobile + f"/orders/{order}/receipts", delivery, employee.auth, key).json() == intake.json()
            receipt = intake.json()["id"]
            batch.append(receipt)
            invoice = {"reference": "Factura SIMULADA", "invoiceDate": date.today().isoformat(),
                       "receiptIds": [receipt], "subtotalCents": (qty - damage) * 300 // 1000,
                       "lines": [{"productId": product, "quantityMilli": qty - damage, "unitCostCents": 300}]}
            assert post(owner.client, resource + "/invoices", invoice, auth).status_code == 409
            assert post(runtime.client, resource + "/invoices", invoice, employee.auth).status_code in {401, 403}
            approved = post(owner.client, root + f"/receipts/{receipt}/approve", {}, auth)
            assert approved.status_code == 200 and approved.json()["orderStatus"] == state

            if index == 0:
                invoice["reference"] += f" {number}"
                if number == 1:
                    billed_damage = {**invoice, "subtotalCents": 2400, "lines": [
                        {**invoice["lines"][0], "quantityMilli": 8000},
                    ]}
                    assert post(owner.client, resource + "/invoices", billed_damage, auth).status_code == 409
                    wrong_price = {**invoice, "subtotalCents": 2170, "lines": [
                        {**invoice["lines"][0], "unitCostCents": 310},
                    ]}
                    assert post(owner.client, resource + "/invoices", wrong_price, auth).status_code == 409
                    assert post(owner.client, resource + "/invoices", {**invoice, "subtotalCents": 2101}, auth).status_code == 422
                    assert owner.client.get(resource).json()["items"][0]["pendingMilli"] == 5000
                key = str(uuid.uuid4())
                with ThreadPoolExecutor(max_workers=2) as executor:
                    matches = list(executor.map(lambda _: post(owner.client, resource + "/invoices", invoice, auth, key), range(2)))
                assert [match.status_code for match in matches] == [201, 201]
                assert matches[0].json() == matches[1].json()
                assert matches[0].json()["match"] == "matched"
                assert post(owner.client, resource + "/invoices", invoice, auth).status_code == 409
            else:
                if number == 2:
                    assert post(owner.client, resource + "/invoices", {**invoice, "receiptIds": [receipts[0][0]]},
                                auth).status_code == 404
                    grouped = {**invoice, "reference": "Factura SIMULADA 1", "receiptIds": batch, "subtotalCents": 3600,
                               "lines": [{"productId": product, "quantityMilli": 12000, "unitCostCents": 300}]}
                    result = post(owner.client, resource + "/invoices", grouped, auth)
                    assert result.status_code == 201 and result.json()["match"] == "matched", result.text
        receipts.append(batch)
        detail = owner.client.get(resource).json()
        assert detail["status"] == "received"
        assert len(detail["invoices"]) == (2 if index == 0 else 1)
        assert sum(invoice["subtotalCents"] for invoice in detail["invoices"]) == 3600
        assert sum(line["quantityMilli"] for invoice in detail["invoices"] for line in invoice["lines"]) == 12000
        employee_view = runtime.client.get(mobile + "/orders/" + order, headers=employee.auth).json()
        assert "invoices" not in employee_view and "supplierId" not in employee_view
        assert "unitCostCents" not in employee_view["items"][0]
        assert owners[1-index].client.get(resource).status_code == 404
        with psycopg.connect(runtime.admin_dsn) as conn:
            assert conn.execute("SELECT stock_milli FROM products WHERE id=%s", (product,)).fetchone() == (17000,)
            assert conn.execute("SELECT delta_milli FROM inventory_movements WHERE receipt_id=ANY(%s::uuid[]) ORDER BY delta_milli",
                                (batch,)).fetchall() == [(5000,), (7000,)]


def test_purchase_invoice_without_legacy_order_price_and_fractional_quantity(runtime: Runtime):
    owner = _signup_owner(runtime, store_name="Compra histórica SIMULADA")
    auth = _owner_headers(owner)
    piece = _create_product(owner, "Empaque SIMULADO")["id"]
    measured = owner.client.post("/api/catalog", headers=auth, json={
        "name": "Grano SIMULADO", "unit": "kg", "priceCents": 1000, "stockMilli": 5000,
    }).json()["id"]
    root = "/api/owner/purchases"

    def send(path, body):
        return owner.client.post(path, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}, json=body)

    order = send(root + "/orders", {"supplier": "Proveedor histórico SIMULADO", "lines": [
        {"productId": piece, "quantityMilli": 1000},
        {"productId": measured, "quantityMilli": 1005, "unitCostCents": 199},
    ]})
    assert order.status_code == 201, order.text
    resource = root + "/orders/" + order.json()["id"]
    assert send(resource + "/issue", {}).status_code == 200
    delivery = send(resource + "/receipts", {"shipmentRef": "Legada SIMULADA", "lines": [
        {"productId": piece, "quantityMilli": 1000}, {"productId": measured, "quantityMilli": 1005},
    ]})
    assert delivery.status_code == 201, delivery.text
    receipt = delivery.json()["id"]
    assert send(root + "/receipts/" + receipt + "/approve", {}).status_code == 200

    body = {"reference": "Factura histórica SIMULADA", "invoiceDate": "2026-12-02",
            "receiptIds": [receipt], "subtotalCents": 250, "lines": [
                {"productId": piece, "quantityMilli": 1000, "unitCostCents": 50},
                {"productId": measured, "quantityMilli": 1005, "unitCostCents": 199},
            ]}
    billed = send(resource + "/invoices", body)
    assert billed.status_code == 201 and billed.json()["match"] == "quantity_only", billed.text
    detail = owner.client.get(resource).json()
    assert detail["supplier"] == "Proveedor histórico SIMULADO" and detail["supplierId"] is None
    invoice, = detail["invoices"]
    assert invoice["subtotalCents"] == 250
    assert {line["productId"]: line["orderedUnitCostCents"] for line in invoice["lines"]} == {piece: None, measured: 199}


def test_gross_margin_reconciles_two_businesses_and_preserves_sale_line_costs(runtime: Runtime):
    import csv
    import io
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from server.payments import apply_payment_pg

    north = _signup_owner(runtime, store_name="Margen Aurora SIMULADO")
    south = _signup_owner(runtime, store_name="Margen Beta SIMULADO")
    report = "/api/owner/margin-report"
    purchases = "/api/owner/purchases"
    day = datetime.now(ZoneInfo("America/Mexico_City")).date()

    def post(owner, path, body, *, mobile=False, key=None, expected=200):
        identity = owner.identity.auth if mobile else _owner_headers(owner)
        response = owner.client.post(path, json=body,
                                     headers={**identity, "Idempotency-Key": key or str(uuid.uuid4())})
        assert response.status_code == expected, response.text
        return response.json()

    def product(owner, name, price, unit="pieza", stock=0, kind="producto"):
        response = owner.client.post("/api/catalog", headers=_owner_headers(owner), json={
            "name": name, "unit": unit, "priceCents": price, "stockMilli": stock, "kind": kind,
        })
        assert response.status_code == 200, response.text
        return response.json()["id"]

    def order(owner, article, cost, qty):
        line = {"productId": article, "quantityMilli": qty}
        if cost is not None:
            line["unitCostCents"] = cost
        result = post(owner, purchases + "/orders", {"supplier": "Proveedor SIMULADO", "lines": [line]}, expected=201)
        path = purchases + "/orders/" + result["id"]
        post(owner, path + "/issue", {})
        return path

    def receive(owner, path, article, qty, damaged=0, concurrent=False):
        delivery = post(owner, path + "/receipts", {"shipmentRef": "SIMULADO " + uuid.uuid4().hex, "lines": [
            {"productId": article, "quantityMilli": qty, "damagedMilli": damaged},
        ]}, expected=201)
        approval = purchases + "/receipts/" + delivery["id"] + "/approve"
        key = str(uuid.uuid4())
        if concurrent:
            with ThreadPoolExecutor(max_workers=2) as workers:
                first, second = workers.map(lambda _: post(owner, approval, {}, key=key), range(2))
                assert first == second
        else:
            post(owner, approval, {}, key=key)
        return delivery["id"]

    def cash(owner, article, qty, total, *, offline=None, key=None):
        return post(owner, f"/api/owner/pos/{owner.tenant_id}/" + ("offline-sales" if offline else "sales"), {
            "items": [{"productId": article, "qtyMilli": qty}], "cashReceivedCents": total, "expectedTotalCents": total,
            **(offline or {}),
        }, mobile=True, key=key)["saleId"]

    assert north.client.get(report).status_code == 403
    assert runtime.client.get(report).status_code == 401
    with psycopg.connect(runtime.admin_dsn) as conn:
        for owner in (north, south):
            conn.execute("INSERT INTO margin_pilot_grants(tenant_id,starts_on,ends_on,approved_by) VALUES (%s,%s,%s,'QA')",
                         (owner.tenant_id, day-timedelta(days=1), day))
    assert north.client.get(report + "/access").json()["periods"]
    assert north.client.get(report, params={"start": day-timedelta(days=2), "end": day}).status_code == 403

    article = product(north, "Cuaderno SIMULADO", 1000)
    another = product(south, "Cuaderno SIMULADO", 1500)
    service = product(north, "Servicio SIMULADO", 2000, kind="servicio")
    receive(north, order(north, article, 600, 10000), article, 10000)
    first = cash(north, article, 4000, 4000)
    partial = order(north, article, 1200, 10000)
    receipt = receive(north, partial, article, 8000, damaged=2000, concurrent=True)
    assert north.client.get(partial).json()["items"][0]["pendingMilli"] == 4000

    with psycopg.connect(runtime.admin_dsn) as conn:
        # The second sale price changes without a stock revision.
        conn.execute("UPDATE products SET price_cents=1500 WHERE id=%s", (article,))
        assert conn.execute("SELECT accepted_milli,unit_cost_cents FROM product_cost_history WHERE receipt_id=%s",
                            (receipt,)).fetchall() == [(6000, 900)]
    second = cash(north, article, 2000, 3000)
    receive(north, partial, article, 4000)
    cash(north, service, 1000, 2000)
    receive(south, order(south, another, 2000, 2000), another, 2000)
    cash(south, another, 1000, 1500)

    conflict_article = product(north, "Conflicto SIMULADO", 1000, stock=1000)
    path = f"/api/owner/pos/{north.tenant_id}/offline-lease"
    lease = post(north, path, {}, mobile=True)
    with psycopg.connect(runtime.admin_dsn) as conn:
        conn.execute("UPDATE products SET stock_milli=0 WHERE id=%s", (conflict_article,))
    retry = str(uuid.uuid4())
    payload = {"leaseId": lease["leaseId"], "occurredAt": lease["issuedAt"]}
    conflict = cash(north, conflict_article, 1000, 1000, offline=payload, key=retry)
    assert cash(north, conflict_article, 1000, 1000, offline=payload, key=retry) == conflict

    result = north.client.get(report)
    assert result.status_code == 200, result.text
    assert result.headers["Cache-Control"] == "no-store"
    summary = result.json()
    totals = summary["totals"]
    assert totals == {"salesCents": 10000, "coveredSalesCents": 7000, "costCents": 4200, "marginCents": 2800,
                      "marginPercent": 40, "unknownSalesCents": 2000, "conflictSalesCents": 1000,
                      "coveredLines": 2, "totalLines": 4, "amountCoveragePercent": 70, "lineCoveragePercent": 50}
    lines = {row["saleId"]: row for row in summary["items"]}
    assert lines[first]["costCents"] == 2400 and lines[second]["costCents"] == 1800
    assert lines[conflict]["status"] == "conflict" and lines[conflict]["costCents"] is None
    assert north.client.get(report, params={"limit": 1}).json()["hasMore"]
    result = north.client.get(report, params={"output": "csv"})
    rows = list(csv.reader(io.StringIO(result.text.lstrip("\ufeff"))))
    assert ["Margen bruto en centavos MXN", "2800"] in rows
    assert next(line for line in rows if line and line[0] == conflict)[-2:] == ["", ""]
    assert south.client.get(report).json()["totals"]["marginCents"] == -500
    assert south.client.get(report, params={"product": article}).json()["items"] == []
    assert north.client.get(report, params={"product": article, "method": "cash", "employee": north.user_id}).json()["totals"]["totalLines"] == 2
    assert north.client.get(report, params={"method": "codi"}).json()["items"] == []
    assert runtime.client.get(report, headers=north.identity.auth).status_code == 401

    measured = product(north, "Grano SIMULADO", 1000, unit="kg", stock=1000)
    receive(north, order(north, measured, 101, 1000), measured, 1000)
    unknown = cash(north, measured, 2000, 2000)
    receive(north, order(north, measured, 101, 1000), measured, 1000)
    fractional = cash(north, measured, 500, 500)
    # The late sale was captured between two approved cost bases.
    late = product(north, "Diferido SIMULADO", 1000)
    receive(north, order(north, late, 600, 4000), late, 4000)
    earlier = post(north, path, {}, mobile=True)
    receive(north, order(north, late, 1200, 4000), late, 4000)
    with psycopg.connect(runtime.admin_dsn) as conn:
        # Reconstruct whole-second ordering independently of test runner speed.
        conn.execute("""UPDATE product_cost_history SET effective_at=to_timestamp(%s + CASE stock_revision
                      WHEN 0 THEN -30 WHEN 1 THEN -20 ELSE 5 END) WHERE product_id=%s""",
                     (earlier["issuedAt"], late))
    offline = cash(north, late, 1000, 1000, offline={"leaseId": earlier["leaseId"], "occurredAt": earlier["issuedAt"]})
    rows = {row["saleId"]: row for row in north.client.get(report).json()["items"]}
    assert rows[unknown]["status"] == "unknown" and rows[fractional]["costCents"] == 51
    assert rows[offline]["costCents"] == 600
    ambiguous = cash(north, late, 1000, 1000, offline={"leaseId": earlier["leaseId"], "occurredAt": earlier["issuedAt"]+5})
    rows = {row["saleId"]: row for row in north.client.get(report).json()["items"]}
    assert rows[ambiguous]["reason"] == "ambiguous_cost_time"

    damaged = receive(north, order(north, conflict_article, 400, 3000), conflict_article, 1000, damaged=1000)
    with psycopg.connect(runtime.admin_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM product_cost_history WHERE receipt_id=%s", (damaged,)).fetchone() == (0,)
    paid_receipt = receive(north, order(north, conflict_article, 0, 3000), conflict_article, 2000)
    zero_cost_sale = cash(north, conflict_article, 1000, 1000)
    with psycopg.connect(runtime.admin_dsn) as conn:
        assert conn.execute("SELECT stock_milli,accepted_milli,unit_cost_cents FROM product_cost_history WHERE receipt_id=%s",
                            (paid_receipt,)).fetchone() == (1000, 2000, 0)
    assert next(row for row in north.client.get(report).json()["items"]
                if row["saleId"] == zero_cost_sale)["costCents"] == 0

    with psycopg.connect(runtime.admin_dsn, row_factory=psycopg.rows.dict_row) as conn:
        fixture = conn.execute("""INSERT INTO sales(tenant_id,store_id,employee_id,status,payment_method,
                                  total_cents,charged_cents,codi_provenance,created_at)
                       SELECT tenant_id,id,%s,'pending','pey',1500,1500,'commercial',
                              (date_trunc('day',now() AT TIME ZONE 'America/Mexico_City') - interval '5 minutes')
                                  AT TIME ZONE 'America/Mexico_City'
                       FROM stores WHERE tenant_id=%s RETURNING id""", (north.user_id, north.tenant_id)).fetchone()
        sale = fixture["id"]
        line = conn.execute("""INSERT INTO sale_items(tenant_id,sale_id,product_id,name,unit,qty_milli,
                                                       unit_price_cents,line_total_cents)
                       VALUES (%s,%s,%s,'Cuaderno SIMULADO','pieza',1000,1500,1500) RETURNING id""",
                            (north.tenant_id, sale, article)).fetchone()["id"]
        conn.execute("""INSERT INTO sale_item_costs(tenant_id,sale_item_id,product_id,basis_revision,
                                                     status,reason,unit_cost_cents,line_cost_cents)
                       SELECT tenant_id,%s,product_id,stock_revision,'known','weighted_average',unit_cost_cents,600
                       FROM product_cost_history WHERE product_id=%s AND unit_cost_cents=600 LIMIT 1""", (line, article))
        conn.commit()
        assert north.client.get(report, params={"method": "codi"}).json()["items"] == []
        with conn.cursor() as cur:
            # The production payment function remains the only transition.
            cur.execute("SELECT set_config('app.tenant_id',%s,true)", (north.tenant_id,))
            assert apply_payment_pg(cur, sale_id=sale, transaction_id="margin-verified", amount_cents=1500, source="webhook") == "applied"
            assert apply_payment_pg(cur, sale_id=sale, transaction_id="margin-verified", amount_cents=1500, source="webhook") == "duplicate_transaction"
            for provenance in ("demo", None):
                row = cur.execute("""INSERT INTO sales(tenant_id,store_id,employee_id,status,payment_method,
                                                       total_cents,charged_cents,codi_provenance)
                       SELECT tenant_id,id,%s,'pending','pey',1500,1,%s FROM stores WHERE tenant_id=%s RETURNING id""",
                                  (north.user_id, provenance, north.tenant_id)).fetchone()
                assert apply_payment_pg(cur, sale_id=row["id"], transaction_id=f"margin-{provenance}",
                                        amount_cents=1, source="webhook") == "applied"
    codi = north.client.get(report, params={"method": "codi"}).json()
    assert codi["totals"]["totalLines"] == 1 and codi["totals"]["costCents"] == 600
    assert codi["otherCodi"]["demo"]["chargedCents"] == codi["otherCodi"]["unclassified"]["chargedCents"] == 1
    assert codi["otherCodi"]["demo"]["ticketCents"] == 1500
    assert north.client.get(report, params={"method": "codi", "start": day-timedelta(days=1)}).json()["items"] == []

    employee = _enroll_phone(runtime)
    invitation = _create_invite(north, employee.phone, can_inventory=False, can_sell=True, can_fiado=False)
    assert _accept_invite(runtime.client, invitation["token"], employee, name="Empleado SIMULADO").status_code == 200
    assert runtime.client.get(report, headers=employee.auth).status_code in (401, 403)
    catalog = _cash_catalog(runtime.client, employee, north.tenant_id).json()
    assert all("unitCostCents" not in item for item in catalog["items"])

    with psycopg.connect(runtime.admin_dsn) as conn:
        latest = conn.execute("SELECT max(stock_revision) FROM product_cost_history WHERE product_id=%s",
                              (article,)).fetchone()[0]
        conn.execute("DELETE FROM product_cost_history WHERE product_id=%s AND stock_revision=%s", (article, latest))
    after_gap = cash(north, article, 1000, 1500)
    rows = {row["saleId"]: row for row in north.client.get(report).json()["items"]}
    assert rows[after_gap]["reason"] == "revision_gap" and rows[first]["costCents"] == 2400

    with psycopg.connect(runtime.admin_dsn) as conn:
        conn.execute("UPDATE products SET unit='kg' WHERE id=%s", (article,))
        assert conn.execute("""SELECT unit_cost_cents FROM product_cost_history
                               WHERE product_id=%s ORDER BY stock_revision DESC LIMIT 1""",
                            (article,)).fetchone() == (None,)
        result = conn.execute("SELECT owner_auth.change_tenant_status(%s,'QA',%s,'active','closed','QA')",
                              (north.tenant_id, uuid.uuid4())).fetchone()[0]
        assert result["status"] == "closed"
    assert north.client.get(report, params={"output": "csv"}).status_code == 200
    assert north.client.get(report, params={"start": day+timedelta(days=1)}).status_code == 403
