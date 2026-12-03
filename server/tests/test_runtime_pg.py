"""Production runtime vertical slice: PG-backed init + verified identity.

Proves the first vertical slice through create_production_app against an
isolated, ephemeral PostgreSQL cluster (its own port and unix socket dir, never
the default 5432 dev cluster). Two tenants sign up with two synthetic RS256
tokens (StaticJwksProvider, no network), and tenant/role are derived only from
the verified identity. Fail-closed startup is asserted too.

The cluster is created with initdb/pg_ctl; when those binaries are absent the
positive tests skip. The config-level fail-closed tests still run because they
need no PostgreSQL.
"""

from __future__ import annotations

import base64
import getpass
import json
import secrets
import shutil
import socket
import subprocess
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from server.auth import AuthConfig, Issuer, StaticJwksProvider, TokenValidator
from server.identity import CHALLENGE_COOKIE_NAME, SESSION_COOKIE_NAME, SESSION_HEADER_NAME
from server.db_pg import set_tenant_context
from server.runtime import create_production_app

REPO_ROOT = Path(__file__).resolve().parents[2]

INITDB = shutil.which("initdb")
PG_CTL = shutil.which("pg_ctl")

ISSUER = "https://test.auth0.example/"
AUDIENCE = "abarpay-api"
KID = "token-kid"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_rsa_key(kid: str) -> tuple[str, dict]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    numbers = key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": _b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }
    return priv, jwk


_PRIV, _JWK = _make_rsa_key(KID)


def make_token(sub: str) -> str:
    now = int(time.time())
    claims = {
        "sub": sub,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "email": sub + "@abarpay.test",
        "name": "Dueño " + sub,
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(claims, _PRIV, algorithm="RS256", headers={"kid": KID})


def build_validator() -> TokenValidator:
    return TokenValidator(
        [Issuer(issuer=ISSUER, audience=AUDIENCE, kind="auth0")],
        providers={ISSUER: StaticJwksProvider({KID: _JWK})},
        clock_skew_seconds=0.0,
    )


def prod_config() -> AuthConfig:
    return AuthConfig(
        issuers=(Issuer(issuer=ISSUER, audience=AUDIENCE, kind="auth0"),),
        secure_cookies=False,
        cookie_samesite="lax",
    )


def _prod_env(dsn: str) -> dict:
    return {
        "ABARPAY_RUNTIME": "production",
        "MODO_DEMO": "false",
        "ABARPAY_PG_DSN": dsn,
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_cluster(base: Path) -> dict:
    base.mkdir(parents=True, exist_ok=True)
    datadir = base / "data"
    datadir.mkdir()
    sockdir = Path("/tmp") / ("abarpay-pg-sock-" + uuid.uuid4().hex[:8])
    sockdir.mkdir()
    user = getpass.getuser()
    port = _free_port()
    subprocess.run(
        [INITDB, "-D", str(datadir), "-U", user, "-A", "trust",
         "--no-locale", "-E", "UTF8", "--no-sync"],
        check=True, capture_output=True, text=True,
    )
    logfile = base / "postgres.log"
    subprocess.run(
        [PG_CTL, "-D", str(datadir), "-l", str(logfile), "-o",
         f"-p {port} -k {sockdir} -h 127.0.0.1", "-w", "start"],
        check=True, capture_output=True, text=True,
    )
    superuser_dsn = f"host=127.0.0.1 port={port} dbname=postgres user={user}"
    service_dsn = f"host=127.0.0.1 port={port} dbname=postgres user=abarpay_service"
    return {
        "datadir": datadir,
        "sockdir": sockdir,
        "superuser_dsn": superuser_dsn,
        "service_dsn": service_dsn,
    }


def _stop_cluster(cluster: dict) -> None:
    subprocess.run(
        [PG_CTL, "-D", str(cluster["datadir"]), "-m", "fast", "-w", "stop"],
        capture_output=True, text=True,
    )
    shutil.rmtree(cluster["sockdir"], ignore_errors=True)


def _apply_migrations(dsn: str) -> None:
    import psycopg

    conn = psycopg.connect(dsn, autocommit=True)
    try:
        with conn.cursor() as cur:
            for name in (
                "001_schema.sql",
                "002_seed.sql",
                "003_onboarding.sql",
                "004_owner_phone.sql",
                "005_employee_phone.sql",
                "006_offline_cash.sql",
                "007_mobile_inventory.sql",
                "008_mobile_receiving.sql",
                "009_pg_codi.sql",
                "010_managed_pg.sql",
                "011_pg_landing.sql",
                "012_private_owner_enrollment.sql",
                "013_console_parity.sql",
                "014_console_operations.sql",
                "015_console_followup.sql",
                "018_owner_phone_transfer.sql",
                "019_pg_till_handover.sql",
                "020_receipt_damage.sql",
                "021_fiado_payment_methods.sql",
                "022_fiado_credit_controls.sql",
                "023_purchase_suppliers_invoices.sql",
                "024_management_lifecycle.sql",
                "025_task_completion.sql",
                "026_margin_reporting.sql",
                "027_support_and_pey.sql",
            ):
                cur.execute((REPO_ROOT / "migrations" / name).read_text(encoding="utf-8"))
    finally:
        conn.close()


def _provision_service_role(superuser_dsn: str) -> None:
    import psycopg

    conn = psycopg.connect(superuser_dsn, autocommit=True)
    try:
        conn.execute("CREATE ROLE abarpay_service LOGIN")
        conn.execute("GRANT abarpay_app TO abarpay_service")
    finally:
        conn.close()


@pytest.fixture(scope="session")
def pg_cluster(tmp_path_factory):
    if not INITDB or not PG_CTL:
        pytest.skip("initdb/pg_ctl not available")
    cluster = _start_cluster(tmp_path_factory.mktemp("pgcluster"))
    yield cluster
    _stop_cluster(cluster)


@pytest.fixture(scope="session")
def migrated_dsn(pg_cluster):
    _apply_migrations(pg_cluster["superuser_dsn"])
    _provision_service_role(pg_cluster["superuser_dsn"])
    return pg_cluster["service_dsn"]


def test_two_tenant_signup_and_verified_identity(migrated_dsn):
    app = create_production_app(
        env=_prod_env(migrated_dsn),
        auth_config=prod_config(),
        validator=build_validator(),
    )
    with TestClient(app) as client:
        token_a = make_token("owner-a")
        resp = client.post(
            "/api/signup",
            json={"name": "Dueño A", "storeName": "Tienda A"},
            headers={"Authorization": "Bearer " + token_a},
        )
        assert resp.status_code == 200, resp.text
        a = resp.json()
        assert a["tenant"]["name"] == "Tienda A"
        assert a["store"]["name"] == "Tienda A"
        assert a["membership"]["role"] == "owner"

        token_b = make_token("owner-b")
        resp = client.post(
            "/api/signup",
            json={"name": "Dueño B", "storeName": "Tienda B"},
            headers={"Authorization": "Bearer " + token_b},
        )
        assert resp.status_code == 200, resp.text
        b = resp.json()

        # Durable, isolated signup: distinct persisted tenants and owners.
        assert a["tenant"]["id"] != b["tenant"]["id"]
        assert a["user"]["id"] != b["user"]["id"]

        # Tenant/role are derived only from the verified identity.
        items_a = client.get(
            "/api/me/memberships", headers={"Authorization": "Bearer " + token_a}
        ).json()["items"]
        assert [m["tenantId"] for m in items_a] == [a["tenant"]["id"]]
        assert items_a[0]["role"] == "owner"

        items_b = client.get(
            "/api/me/memberships", headers={"Authorization": "Bearer " + token_b}
        ).json()["items"]
        assert [m["tenantId"] for m in items_b] == [b["tenant"]["id"]]
        assert items_b[0]["role"] == "owner"

        # Cross-tenant store selection is rejected; own selection succeeds.
        resp = client.post(
            "/api/session/store",
            json={"tenantId": b["tenant"]["id"]},
            headers={"Authorization": "Bearer " + token_a},
        )
        assert resp.status_code == 403

        resp = client.post(
            "/api/session/store",
            json={"tenantId": a["tenant"]["id"]},
            headers={"Authorization": "Bearer " + token_a},
        )
        assert resp.status_code == 200, resp.text
        session_token = resp.json()["sessionToken"]

        # The selected tenant is served back from the verified session.
        tenant = client.get(
            "/api/tenant", headers={SESSION_HEADER_NAME: session_token}
        ).json()
        assert tenant["id"] == a["tenant"]["id"]
        assert tenant["name"] == "Tienda A"


def test_health_reports_production_pg(migrated_dsn):
    app = create_production_app(
        env=_prod_env(migrated_dsn),
        auth_config=prod_config(),
        validator=build_validator(),
    )
    with TestClient(app) as client:
        body = client.get("/api/health").json()
        assert body["status"] == "ok"
        assert body["runtime"] == "production"
        assert body["pg"] == "ok"


def test_fail_closed_demo_mode():
    with pytest.raises(RuntimeError, match="MODO_DEMO"):
        create_production_app(
            env={"ABARPAY_RUNTIME": "production", "MODO_DEMO": "true",
                 "ABARPAY_PG_DSN": "host=127.0.0.1"},
            auth_config=prod_config(),
            validator=build_validator(),
        )


def test_fail_closed_missing_dsn():
    with pytest.raises(RuntimeError, match="ABARPAY_PG_DSN"):
        create_production_app(
            env={"ABARPAY_RUNTIME": "production", "MODO_DEMO": "false"},
            auth_config=prod_config(),
            validator=build_validator(),
        )


def test_fail_closed_no_oidc_issuer():
    with pytest.raises(RuntimeError, match="OIDC issuer"):
        create_production_app(
            env={"ABARPAY_RUNTIME": "production", "MODO_DEMO": "false",
                 "ABARPAY_PG_DSN": "host=127.0.0.1"},
        )


def test_fail_closed_unmigrated_schema(tmp_path):
    if not INITDB or not PG_CTL:
        pytest.skip("initdb/pg_ctl not available")
    cluster = _start_cluster(tmp_path / "fresh")
    try:
        with pytest.raises(RuntimeError):
            create_production_app(
                env=_prod_env(cluster["service_dsn"]),
                auth_config=prod_config(),
                validator=build_validator(),
            )
    finally:
        _stop_cluster(cluster)

def test_health_degraded_returns_503(migrated_dsn):
    app = create_production_app(
        env=_prod_env(migrated_dsn),
        auth_config=prod_config(),
        validator=build_validator(),
    )
    app.state.pool.close()
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["pg"] == "error"


def test_fail_closed_superuser_login(tmp_path):
    if not INITDB or not PG_CTL:
        pytest.skip("initdb/pg_ctl not available")
    cluster = _start_cluster(tmp_path / "super")
    try:
        _apply_migrations(cluster["superuser_dsn"])
        with pytest.raises(RuntimeError, match="login principal"):
            create_production_app(
                env=_prod_env(cluster["superuser_dsn"]),
                auth_config=prod_config(),
                validator=build_validator(),
            )
    finally:
        _stop_cluster(cluster)


NL = chr(10)
EMAIL_CLAIM = "https://abarpay.app/email"
NAME_CLAIM = "https://abarpay.app/name"


def make_token_ns(sub: str) -> str:
    now = int(time.time())
    claims = {
        "sub": sub,
        "iss": ISSUER,
        "aud": AUDIENCE,
        EMAIL_CLAIM: sub + "@abarpay.test",
        NAME_CLAIM: "Dueño " + sub,
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(claims, _PRIV, algorithm="RS256", headers={"kid": KID})


def build_validator_ns() -> TokenValidator:
    issuer = Issuer(
        issuer=ISSUER,
        audience=AUDIENCE,
        kind="auth0",
        email_claim=EMAIL_CLAIM,
        name_claim=NAME_CLAIM,
    )
    return TokenValidator(
        [issuer],
        providers={ISSUER: StaticJwksProvider({KID: _JWK})},
        clock_skew_seconds=0.0,
    )


def prod_config_ns() -> AuthConfig:
    return AuthConfig(
        issuers=(
            Issuer(
                issuer=ISSUER,
                audience=AUDIENCE,
                kind="auth0",
                email_claim=EMAIL_CLAIM,
                name_claim=NAME_CLAIM,
            ),
        ),
        secure_cookies=False,
        cookie_samesite="lax",
    )


def _make_device_key() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return priv, pub


def sign_device(private_pem: str, message: str) -> str:
    key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
    signature = key.sign(message.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode("ascii")


def parse_qr(qr: str) -> dict:
    parsed = urllib.parse.urlparse(qr)
    query = urllib.parse.parse_qs(parsed.query)
    return {
        "id": parsed.path.rstrip("/").split("/")[-1],
        "code": query["code"][0],
        "nonce": query["nonce"][0],
        "exp": int(query["exp"][0]),
        "intent": query["intent"][0],
    }


def cookie_value(response, name: str) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(name + "="):
            return header.split(";", 1)[0].split("=", 1)[1]
    return None


def _qr_login(client, token, device_id, device_priv, device_pub, tenant_id):
    registered = client.post(
        "/api/auth/device/register",
        json={"deviceId": device_id, "publicKey": device_pub, "label": "Pixel"},
        headers={"Authorization": "Bearer " + token},
    )
    assert registered.status_code == 200, registered.text

    created = client.post("/api/auth/challenge", json={"intent": "browser_login"})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body.get("qrSvg"), "qrSvg debe estar presente en el reto"
    qr = parse_qr(body["qr"])
    assert qr["id"] == body["challengeId"]
    browser_cookie = cookie_value(created, CHALLENGE_COOKIE_NAME)
    assert browser_cookie

    payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant_id])
    signature = sign_device(device_priv, payload)

    approved = client.post(
        "/api/auth/challenge/" + qr["id"] + "/approve",
        json={"deviceSignature": signature, "code": qr["code"], "deviceId": device_id},
        headers={"Authorization": "Bearer " + token},
    )
    assert approved.status_code == 200, approved.text

    exchanged = client.post("/api/auth/challenge/" + qr["id"] + "/exchange")
    assert exchanged.status_code == 200, exchanged.text
    data = exchanged.json()
    assert data["tenant"]["id"] == tenant_id
    return qr["id"], data["csrfToken"], browser_cookie


def test_namespaced_email_claim():
    validator = build_validator_ns()
    now = int(time.time())
    root = jwt.encode(
        {"sub": "u1", "iss": ISSUER, "aud": AUDIENCE, "email": "root@abarpay.test",
         "iat": now, "exp": now + 3600},
        _PRIV, algorithm="RS256", headers={"kid": KID},
    )
    assert validator.validate_access_token(root).email == "root@abarpay.test"

    namespaced = jwt.encode(
        {"sub": "u1", "iss": ISSUER, "aud": AUDIENCE, EMAIL_CLAIM: "ns@abarpay.test",
         "iat": now, "exp": now + 3600},
        _PRIV, algorithm="RS256", headers={"kid": KID},
    )
    assert validator.validate_access_token(namespaced).email == "ns@abarpay.test"


def test_owner_journey_two_tenants(migrated_dsn):
    app = create_production_app(
        env=_prod_env(migrated_dsn),
        auth_config=prod_config_ns(),
        validator=build_validator_ns(),
    )
    client_a = TestClient(app)
    client_b = TestClient(app)
    device_a_priv, device_a_pub = _make_device_key()
    device_b_priv, device_b_pub = _make_device_key()
    try:
        # ---- tenant A: signup via namespaced-email OIDC token ----
        token_a = make_token_ns("journey-a")
        resp = client_a.post(
            "/api/signup",
            json={"name": "Dueño A", "storeName": "Tienda A"},
            headers={"Authorization": "Bearer " + token_a},
        )
        assert resp.status_code == 200, resp.text
        a = resp.json()
        assert a["user"]["email"] == "journey-a@abarpay.test"
        assert a["membership"]["role"] == "owner"

        # ---- QR binding + one-time exchange -> owner session ----
        challenge_a, csrf_a, cookie_a = _qr_login(
            client_a, token_a, "device-a", device_a_priv, device_a_pub, a["tenant"]["id"]
        )

        # one-time redemption: replaying the original challenge cookie fails
        client_a.cookies.set(CHALLENGE_COOKIE_NAME, cookie_a)
        assert client_a.post("/api/auth/challenge/" + challenge_a + "/exchange").status_code == 409

        # trusted session derives tenant from verified identity
        tenant_a = client_a.get("/api/tenant").json()
        assert tenant_a["id"] == a["tenant"]["id"]
        assert tenant_a["name"] == "Tienda A"

        # CSRF is required for a cookie-session state change
        assert client_a.post(
            "/api/catalog", json={"name": "X", "unit": "pieza", "priceCents": 1}
        ).status_code == 403

        # ---- add a product + identical-SKU barcode ----
        resp = client_a.post(
            "/api/catalog",
            json={"name": "Refresco", "unit": "pieza", "priceCents": 1500, "stockMilli": 10000},
            headers={"X-CSRF-Token": csrf_a},
        )
        assert resp.status_code == 200, resp.text
        product_a = resp.json()
        assert product_a["name"] == "Refresco"

        resp = client_a.post(
            "/api/barcode/link",
            json={"productId": product_a["id"], "code": "7501000000001"},
            headers={"X-CSRF-Token": csrf_a},
        )
        assert resp.status_code == 200, resp.text

        # ---- first cash sale with Idempotency-Key ----
        idem_a = str(uuid.uuid4())
        resp = client_a.post(
            "/api/sales",
            json={"items": [{"productId": product_a["id"], "qtyMilli": 1000}], "cashReceivedCents": 1500},
            headers={"X-CSRF-Token": csrf_a, "Idempotency-Key": idem_a},
        )
        assert resp.status_code == 200, resp.text
        sale_a = resp.json()
        assert sale_a["status"] == "paid_cash"
        assert sale_a["totalCents"] == 1500
        assert sale_a["changeCents"] == 0

        # idempotent replay returns the prior receipt (same key, same saleId)
        replay = client_a.post(
            "/api/sales",
            json={"items": [{"productId": product_a["id"], "qtyMilli": 1000}], "cashReceivedCents": 1500},
            headers={"X-CSRF-Token": csrf_a, "Idempotency-Key": idem_a},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["id"] == sale_a["id"]

        # changed body with the same key is rejected
        changed = client_a.post(
            "/api/sales",
            json={"items": [{"productId": product_a["id"], "qtyMilli": 2000}], "cashReceivedCents": 3000},
            headers={"X-CSRF-Token": csrf_a, "Idempotency-Key": idem_a},
        )
        assert changed.status_code == 409

        # visible receipt
        receipt = client_a.get("/api/sales/" + sale_a["id"]).json()
        assert receipt["id"] == sale_a["id"]
        assert len(receipt["items"]) == 1
        assert receipt["items"][0]["name"] == "Refresco"

        # exactly one ledger payment and one inventory movement
        with app.state.pool.connection() as conn:
            set_tenant_context(conn, tenant_id=a["tenant"]["id"], user_id="")
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM payments WHERE sale_id = %s::uuid", (sale_a["id"],))
                assert cur.fetchone()[0] == 1
                cur.execute("SELECT count(*) FROM inventory_movements WHERE sale_id = %s::uuid", (sale_a["id"],))
                assert cur.fetchone()[0] == 1

        # ---- tenant B ----
        token_b = make_token_ns("journey-b")
        resp = client_b.post(
            "/api/signup",
            json={"name": "Dueño B", "storeName": "Tienda B"},
            headers={"Authorization": "Bearer " + token_b},
        )
        assert resp.status_code == 200, resp.text
        b = resp.json()
        _challenge_b, csrf_b, _cookie_b = _qr_login(
            client_b, token_b, "device-b", device_b_priv, device_b_pub, b["tenant"]["id"]
        )

        # identical SKU in two stores (per-tenant barcode uniqueness)
        resp = client_b.post(
            "/api/catalog",
            json={"name": "Refresco", "unit": "pieza", "priceCents": 2000, "stockMilli": 5000},
            headers={"X-CSRF-Token": csrf_b},
        )
        assert resp.status_code == 200, resp.text
        product_b = resp.json()
        resp = client_b.post(
            "/api/barcode/link",
            json={"productId": product_b["id"], "code": "7501000000001"},
            headers={"X-CSRF-Token": csrf_b},
        )
        assert resp.status_code == 200, resp.text

        idem_b = str(uuid.uuid4())
        resp = client_b.post(
            "/api/sales",
            json={"items": [{"productId": product_b["id"], "qtyMilli": 1000}], "cashReceivedCents": 2000},
            headers={"X-CSRF-Token": csrf_b, "Idempotency-Key": idem_b},
        )
        assert resp.status_code == 200, resp.text
        sale_b = resp.json()
        assert sale_b["totalCents"] == 2000

        # ---- B1-style isolation ----
        catalog_a = client_a.get("/api/catalog").json()["items"]
        assert [p["id"] for p in catalog_a] == [product_a["id"]]
        catalog_b = client_b.get("/api/catalog").json()["items"]
        assert [p["id"] for p in catalog_b] == [product_b["id"]]

        assert client_a.get("/api/sales/" + sale_b["id"]).status_code == 404
        resp = client_a.post(
            "/api/sales",
            json={"items": [{"productId": product_b["id"], "qtyMilli": 1000}]},
            headers={"X-CSRF-Token": csrf_a},
        )
        assert resp.status_code == 404
    finally:
        app.state.pool.close()


def test_owner_phone_enrollment_and_qr_without_oidc(migrated_dsn, pg_cluster):
    import psycopg
    from phonenumbers import PhoneNumberType, example_number_for_type

    from server.owner_phone import PhoneSettings

    inbox = []
    app = create_production_app(
        env={**_prod_env(migrated_dsn), "SECURE_COOKIES": "false"},
        phone_settings=PhoneSettings(secrets.token_bytes(32), lambda number, code: inbox.append((number, code))),
    )
    prefix = "/api/auth/owner/"
    phone = str(example_number_for_type("MX", PhoneNumberType.MOBILE).national_number)
    key, pub = _make_device_key()
    device = str(uuid.uuid4())

    def send(client, target, public_key):
        return client.post(
            prefix + "phone/start",
            json={"phone": phone, "deviceId": target, "publicKey": public_key},
        )

    with TestClient(app) as client, TestClient(app) as other:
        started = send(client, device, pub)
        assert started.status_code == 200
        assert inbox[0][0] == "+52" + phone
        assert set(started.json()) == {"challengeId", "retryAfterSeconds"}
        challenge = started.json()["challengeId"]
        otp_body = {
            "challengeId": challenge,
            "signature": sign_device(key, f"abarpay-owner-enroll:{challenge}"),
            "code": inbox[0][1],
        }
        assert send(client, device, pub).status_code == 429
        malformed = client.post(prefix + "phone/verify", json={**otp_body, "code": "entrada inválida"})
        assert malformed.status_code == 422
        assert "entrada inválida" not in malformed.text
        wrong_code = "000000" if otp_body["code"] != "000000" else "000001"
        assert client.post(prefix + "phone/verify", json={**otp_body, "code": wrong_code}).status_code == 401
        assert client.post(prefix + "phone/verify", json={**otp_body, "signature": "invalid"}).status_code == 401
        verified = client.post(prefix + "phone/verify", json=otp_body)
        assert verified.status_code == 200
        assert verified.headers["Cache-Control"] == "no-store"
        assert client.post(prefix + "phone/verify", json=otp_body).status_code == 401
        auth = {"Authorization": "Bearer " + verified.json()["accessToken"]}

        signup = {"name": "Dueña de prueba", "storeName": "Tienda simulada"}
        first = client.post("/api/signup", headers=auth, json=signup)
        assert first.status_code == 200
        tenant = first.json()["tenant"]
        assert first.json()["user"]["email"] == ""
        assert client.post("/api/signup", headers=auth, json=signup).json()["tenant"] == tenant
        assert client.post("/api/session/store", headers=auth, json={"tenantId": tenant["id"]}).status_code == 403
        assert client.post(
            "/api/auth/device/register", headers=auth, json={"deviceId": device, "publicKey": pub}
        ).status_code == 403

        challenge = client.post(prefix + "device/start", json={"deviceId": device}).json()["challengeId"]
        proof = {"challengeId": challenge, "signature": sign_device(key, f"abarpay-owner-signin:{challenge}")}
        reentry = client.post(prefix + "device/verify", json=proof)
        assert reentry.status_code == 200
        assert len(inbox) == 1
        assert client.post(prefix + "device/verify", json=proof).status_code == 401
        auth = {"Authorization": "Bearer " + reentry.json()["accessToken"]}

        # Simulate the cooldown without sleeping or changing the challenge TTL.
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE owner_auth.challenges SET created_at = created_at - interval '31 seconds'")
        other_key, other_pub = _make_device_key()
        other_device = str(uuid.uuid4())
        other_begin = send(other, other_device, other_pub)
        assert other_begin.status_code == 200
        other_challenge = other_begin.json()["challengeId"]
        assert other.post(prefix + "phone/verify", json={
            "challengeId": other_challenge,
            "signature": sign_device(other_key, f"abarpay-owner-enroll:{other_challenge}"),
            "code": inbox[1][1],
        }).status_code == 409

        created = client.post("/api/auth/challenge", json={"intent": "browser_login"})
        qr = parse_qr(created.json()["qr"])
        approved_path = f"/api/auth/challenge/{qr['id']}/approve"
        exchange_path = f"/api/auth/challenge/{qr['id']}/exchange"
        payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant["id"]])
        approval = {
            "deviceId": device,
            "tenantId": tenant["id"],
            "code": qr["code"],
            "deviceSignature": sign_device(key, payload),
        }
        assert client.post(approved_path, headers=auth, json=approval).status_code == 200
        assert other.post(exchange_path).status_code == 403
        exchanged = client.post(exchange_path)
        assert exchanged.status_code == 200
        assert exchanged.json()["tenant"]["id"] == tenant["id"]
        assert client.get("/api/tenant").json()["id"] == tenant["id"]
        cookie = cookie_value(created, CHALLENGE_COOKIE_NAME)
        client.cookies.set(CHALLENGE_COOKIE_NAME, cookie)
        assert client.post(exchange_path).status_code == 409

        csrf = {"X-CSRF-Token": exchanged.json()["csrfToken"]}
        product = client.post("/api/catalog", headers=csrf, json={
            "name": "Arroz SIMULADO", "unit": "pieza", "priceCents": 1950, "stockMilli": 1000,
        }).json()
        mobile_path = f"/api/owner/pos/{tenant['id']}"
        assert client.get(mobile_path + "/catalog", headers=auth).json()["items"][0]["id"] == product["id"]
        assert client.get(mobile_path + "/catalog").status_code == 401

        request = {
            "items": [{"productId": product["id"], "qtyMilli": 1000}],
            "cashReceivedCents": 2000, "expectedTotalCents": 1950,
        }
        key_header = {**auth, "Idempotency-Key": str(uuid.uuid4())}
        assert client.post(mobile_path + "/sales", headers=auth, json=request).status_code == 422
        assert client.post(
            mobile_path + "/sales", headers=key_header,
            json={**request, "expectedTotalCents": 1800},
        ).status_code == 409

        def send_sale():
            return client.post(mobile_path + "/sales", headers=key_header, json=request)

        # A duplicate can arrive while the original still holds the last unit.
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, duplicate = list(pool.map(lambda _: send_sale(), range(2)))
        assert first.status_code == duplicate.status_code == 200
        assert first.json() == duplicate.json()
        sale = first.json()
        assert sale["totalCents"] == 1950 and sale["changeCents"] == 50

        product_url = "/api/catalog/" + product["id"]
        changed = {"name": "Arroz editado", "unit": "bolsa", "priceCents": 2100}
        assert client.patch(product_url, json=changed).status_code == 403
        updated = client.patch(product_url, headers=csrf, json=changed)
        assert updated.status_code == 200 and updated.json()["priceCents"] == 2100
        assert updated.json()["stockMilli"] == 0
        assert send_sale().json() == sale
        assert client.post(
            mobile_path + "/sales", headers=key_header,
            json={**request, "cashReceivedCents": 2300},
        ).status_code == 409
        history = client.get("/api/sales").json()["items"]
        assert [(item["saleId"], item["totalCents"]) for item in history] == [(sale["saleId"], 1950)]
        overview = client.get("/api/owner/overview").json()
        assert (overview["cashSaleCount"], overview["cashSalesCents"]) == (1, 1950)
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            assert conn.execute("SELECT count(*) FROM payments WHERE sale_id = %s", (sale["saleId"],)).fetchone() == (1,)
            assert conn.execute(
                "SELECT count(*) FROM inventory_movements WHERE sale_id = %s", (sale["saleId"],),
            ).fetchone() == (1,)

        second = other.post(prefix + "phone/start", json={
            "phone": "5512345678", "deviceId": other_device, "publicKey": other_pub,
        })
        assert second.status_code == 200
        enrollment = second.json()["challengeId"]
        second_phone = other.post(prefix + "phone/verify", json={
            "challengeId": enrollment, "code": inbox[-1][1],
            "signature": sign_device(other_key, f"abarpay-owner-enroll:{enrollment}"),
        })
        assert second_phone.status_code == 200
        other_auth = {"Authorization": "Bearer " + second_phone.json()["accessToken"]}
        other_signup = other.post("/api/signup", json={
            "name": "Dueño B", "storeName": "Tienda B",
        }, headers=other_auth)
        assert other_signup.status_code == 200
        other_tenant = other_signup.json()["tenant"]["id"]
        assert other.get(mobile_path + "/catalog", headers=other_auth).status_code == 403
        second_qr = parse_qr(other.post("/api/auth/challenge", json={"intent": "browser_login"}).json()["qr"])
        second_path = "/api/auth/challenge/" + second_qr["id"]
        second_payload = NL.join([
            second_qr["id"], second_qr["nonce"], str(second_qr["exp"]), second_qr["intent"], other_tenant,
        ])
        assert other.post(second_path + "/approve", headers=other_auth, json={
            "deviceId": other_device, "tenantId": other_tenant, "code": second_qr["code"],
            "deviceSignature": sign_device(other_key, second_payload),
        }).status_code == 200
        other_session = other.post(second_path + "/exchange")
        assert other_session.status_code == 200
        assert other.get("/api/sales").json()["items"] == []
        assert other.get("/api/sales/" + sale["saleId"]).status_code == 404
        assert other.patch(product_url, headers={"X-CSRF-Token": other_session.json()["csrfToken"]},
                           json=changed).status_code == 404

        session_token = client.cookies.get(SESSION_COOKIE_NAME)
        assert session_token
        assert client.post("/api/session/logout").status_code == 403
        assert client.get("/api/tenant").status_code == 200
        assert client.post("/api/session/logout", headers=csrf).status_code == 204
        assert client.cookies.get(SESSION_COOKIE_NAME) is None
        assert client.get("/api/tenant", headers={SESSION_HEADER_NAME: session_token}).status_code == 401
        assert other.get("/api/tenant").status_code == 200


def test_owner_inventory_fiado_expenses_and_team_are_tenant_scoped(migrated_dsn, pg_cluster):
    import psycopg

    app = create_production_app(
        env=_prod_env(migrated_dsn), auth_config=prod_config(), validator=build_validator(),
    )

    def owner_session(client, name):
        token = make_token(name)
        response = client.post(
            "/api/signup", headers={"Authorization": "Bearer " + token},
            json={"name": name, "storeName": name},
        )
        assert response.status_code == 200
        tenant_id = response.json()["tenant"]["id"]
        private, public = _make_device_key()
        _, csrf, _ = _qr_login(client, token, name, private, public, tenant_id)
        return tenant_id, {"X-CSRF-Token": csrf}

    with TestClient(app) as owner, TestClient(app) as other:
        tenant_id, csrf = owner_session(owner, "Tienda operaciones A")
        _, other_csrf = owner_session(other, "Tienda operaciones B")

        def submit(client, path, body, headers, key=None):
            return client.post(path, json=body, headers={
                **headers, "Idempotency-Key": key or str(uuid.uuid4()),
            })

        catalog = owner.post("/api/catalog", headers=csrf, json={
            "name": "Producto control", "unit": "pieza", "priceCents": 1800, "stockMilli": 2000,
        })
        assert catalog.status_code == 200
        product_id = catalog.json()["id"]
        stock_path = f"/api/owner/inventory/{product_id}/adjust"
        stock_body = {"stockMilli": 6000, "expectedStockMilli": 2000, "reason": "Conteo de prueba"}
        stock_key = str(uuid.uuid4())
        assert submit(owner, stock_path, stock_body, {}).status_code == 403
        assert submit(owner, stock_path, stock_body, csrf, stock_key).json()["stockMilli"] == 6000
        assert submit(owner, stock_path, stock_body, csrf, stock_key).json()["duplicate"]
        assert submit(owner, stock_path, stock_body, csrf).status_code == 409
        inventory = owner.get("/api/owner/inventory").json()
        assert inventory["items"][0]["stockMilli"] == 6000
        assert [(r["deltaMilli"], r["reason"]) for r in inventory["movements"]] == [(4000, "Ajuste: Conteo de prueba")]
        assert other.get("/api/owner/inventory").json() == {"items": [], "total": 0, "movements": []}
        assert submit(other, stock_path, stock_body, other_csrf).status_code == 404

        customers_path = "/api/owner/fiado/customers"
        customer_key = str(uuid.uuid4())
        customer = submit(owner, customers_path, {"name": "Cliente QA"}, csrf, customer_key)
        assert customer.status_code == 200
        assert submit(owner, customers_path, {"name": "Cliente QA"}, csrf, customer_key).json() == customer.json()
        customer_path = customers_path + "/" + customer.json()["id"]
        entries_path = customer_path + "/entries"
        assert submit(owner, entries_path, {
            "kind": "charge", "amountCents": 8000, "note": "Anotación QA",
        }, csrf).status_code == 200
        payment_key = str(uuid.uuid4())
        payment = {"kind": "payment", "amountCents": 3000, "note": "Abono QA"}
        first_payment = submit(owner, entries_path, payment, csrf, payment_key)
        assert first_payment.status_code == 200
        assert submit(owner, entries_path, payment, csrf, payment_key).json() == first_payment.json()
        assert submit(owner, entries_path, {**payment, "amountCents": 5100}, csrf).status_code == 409
        detail = owner.get(customer_path).json()
        assert detail["balanceCents"] == 5000
        assert [row["kind"] for row in detail["items"]] == ["payment", "charge"]
        assert owner.get(customers_path).json()["items"][0]["balanceCents"] == 5000
        assert other.get(customers_path).json() == {"items": []}
        assert other.get(customer_path).status_code == 404
        assert submit(other, entries_path, payment, other_csrf).status_code == 404

        expense_path = "/api/owner/expenses"
        expense = {"amountCents": 2550, "note": "Material de prueba"}
        expense_key = str(uuid.uuid4())
        recorded = submit(owner, expense_path, expense, csrf, expense_key)
        assert recorded.status_code == 200
        assert submit(owner, expense_path, expense, csrf, expense_key).json() == recorded.json()
        expenses = owner.get(expense_path).json()
        assert expenses["totalCents"] == 2550
        assert len(expenses["items"]) == 1
        assert other.get(expense_path).json() == {"items": [], "totalCents": 0}

        # Equipo manages people who have already been linked. Seed this prior
        # membership directly and exercise management with normal sessions.
        employee_sub = "empleado-operaciones-qa"
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            employee_id, = conn.execute(
                "INSERT INTO users (email, name, idp, external_sub) VALUES (%s, %s, 'auth0', %s) RETURNING id",
                ("empleada@example.test", "Empleada QA", employee_sub),
            ).fetchone()
            conn.execute(
                "INSERT INTO memberships (user_id, tenant_id, role) VALUES (%s, %s, 'employee')",
                (employee_id, tenant_id),
            )
        employee = {"Authorization": "Bearer " + make_token(employee_sub)}
        member_path = f"/api/tenant/members/{employee_id}"
        assert other.patch(member_path, json={"canInventory": True}, headers=other_csrf).status_code == 404
        permissions = owner.patch(member_path, json={"canInventory": True, "canSell": True}, headers=csrf)
        assert permissions.status_code == 200 and permissions.json()["canInventory"]
        assert str(employee_id) in {row["userId"] for row in owner.get("/api/tenant/members").json()["items"]}
        assert str(employee_id) not in {row["userId"] for row in other.get("/api/tenant/members").json()["items"]}
        member_session = other.post("/api/session/store", json={"tenantId": tenant_id}, headers=employee)
        assert member_session.status_code == 200
        assert other.get("/api/owner/expenses").status_code == 403
        assert owner.patch(member_path, json={"active": False}, headers=csrf).json()["active"] is False
        assert other.get("/api/catalog").status_code == 403


def test_mobile_inventory_round_and_receiving(migrated_dsn, pg_cluster, monkeypatch):
    import psycopg
    from server.owner_phone import PhoneSettings

    monkeypatch.setenv("ABARPAY_INVENTORY_V2", "1")
    monkeypatch.setenv("ABARPAY_INVENTORY_RECEIVING", "1")
    inbox = []
    app = create_production_app(
        env=_prod_env(migrated_dsn),
        phone_settings=PhoneSettings(secrets.token_bytes(32), lambda _, code: inbox.append(code)),
    )

    def enroll(client, phone):
        private, public = _make_device_key()
        started = client.post("/api/auth/owner/phone/start", json={
            "phone": phone, "deviceId": str(uuid.uuid4()), "publicKey": public,
        })
        assert started.status_code == 200, started.text
        challenge = started.json()["challengeId"]
        verified = client.post("/api/auth/owner/phone/verify", json={
            "challengeId": challenge,
            "signature": sign_device(private, "abarpay-owner-enroll:" + challenge), "code": inbox[-1],
        })
        assert verified.status_code == 200, verified.text
        return {"Authorization": "Bearer " + verified.json()["accessToken"]}

    with TestClient(app) as client:
        owner = enroll(client, "5512340001")
        employee = enroll(client, "5512340002")
        store = client.post("/api/signup", headers=owner, json={"name": "Dueña QA", "storeName": "Inventario QA"})
        assert store.status_code == 200, store.text
        tenant = store.json()["tenant"]["id"]
        employee_id = client.get("/api/me/memberships", headers=employee).json()["actorId"]
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("""INSERT INTO memberships (tenant_id, user_id, role, can_inventory, can_sell)
                            VALUES (%s, %s, 'employee', true, true)""", (tenant, employee_id))
            conn.execute("UPDATE users SET name = 'Empleado QA' WHERE id = %s", (employee_id,))
            product = str(conn.execute(
                """INSERT INTO products (tenant_id, name, aliases, unit, price_cents, stock_milli, category)
                   VALUES (%s, 'Café 250 g', '["molido"]', 'pieza', 1800, 2000, 'Despensa') RETURNING id""",
                (tenant,),
            ).fetchone()[0])
            conn.execute("INSERT INTO barcodes (tenant_id, product_id, code) VALUES (%s, %s, '0742')", (tenant, product))
        base = f"/api/mobile/{tenant}/inventory/v2"
        item = f"/products/{product}"

        def write(path, data, headers=owner, key=None):
            return client.post(base + path, json=data, headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())})

        snapshot = client.get(base, headers=employee, params={"q": " cafe ", "category": "Despensa"}).json()
        assert snapshot["total"] == 1 and snapshot["counts"] == {"out": 0, "low": 1, "review": 0}
        assert client.get(base + "/barcode", params={"code": "0742"}, headers=employee).json()["id"] == product
        assert client.get(base, params={"q": "0742"}, headers=employee).json()["items"][0]["id"] == product
        initial = snapshot["items"][0]["stockRevision"]
        sale = client.post(f"/api/owner/pos/{tenant}/sales",
                           headers={**employee, "Idempotency-Key": str(uuid.uuid4())},
                           json={"items": [{"productId": product, "qtyMilli": 1000}],
                                 "expectedTotalCents": 1800, "cashReceivedCents": 1800})
        assert sale.status_code == 200, sale.text
        assert write(item + "/operations", {"kind": "entry", "quantityMilli": 1000, "reason": "QA"}).status_code == 200
        stale = write(item + "/operations", {"kind": "count", "quantityMilli": 0, "expectedRevision": initial}, employee)
        assert stale.status_code == 409, stale.text
        assert stale.json()["code"] == "STALE_STOCK" and stale.json()["stockMilli"] == 2000
        assert client.get(base, headers=employee, params={"status": "review"}).json()["total"] == 1

        body = {"kind": "count", "quantityMilli": 0, "expectedRevision": stale.json()["stockRevision"]}
        retry_key = str(uuid.uuid4())
        recorded = write(item + "/operations", body, employee, retry_key)
        assert recorded.status_code == 200, recorded.text
        assert write(item + "/operations", body, employee, retry_key).json() == recorded.json()
        assert write(item + "/operations", {**body, "quantityMilli": 1000}, employee, retry_key).json()["code"] == "IDEMPOTENCY_MISMATCH"
        assert write(item + "/operations", {"kind": "exit", "quantityMilli": 1000, "reason": "QA"}, employee).json()["code"] == "INSUFFICIENT_STOCK"
        case = "/cases/" + stale.json()["caseId"] + "/resolve"
        resolution = {"reason": "Revisé el conteo", "movementId": recorded.json()["movementId"]}
        assert write(case, resolution, employee).status_code == 403
        assert write(case, resolution).status_code == 200
        resolved = client.get(base + item, headers=employee).json()["cases"][0]
        assert resolved["resolutionReason"] == "Revisé el conteo"
        assert resolved["resolutionMovementId"] == recorded.json()["movementId"]
        assert write(item + "/operations", {
            "kind": "entry", "quantityMilli": 1000, "reason": "QA", "unit": "kg",
        }).json()["code"] == "UNIT_CHANGED"
        movement = client.get(base + item + "/history", headers=employee).json()["items"][0]
        assert movement["actor"] == "Empleado QA" and movement["deltaMilli"] == -2000
        assert write("/voice", {"text": "cero cafe 250 g"}, employee).json()["items"][0]["qtyMilli"] == 0

        order_body = {"supplier": "Proveedor QA", "lines": [
            {"productId": product, "quantityMilli": 12000, "unitCostCents": 200},
        ]}
        assert write("/orders", order_body, employee).status_code == 403
        order = "/orders/" + write("/orders", order_body).json()["id"]
        assert write(order + "/issue", {}).status_code == 200
        assert "unitCostCents" not in client.get(base + order, headers=employee).json()["items"][0]
        receipt_body = {"shipmentRef": "QA-1", "lines": [{"productId": product, "quantityMilli": 8000}]}
        receipt_key = str(uuid.uuid4())
        receipt = write(order + "/receipts", receipt_body, employee, receipt_key)
        assert receipt.status_code == 201, receipt.text
        assert receipt.json() == write(order + "/receipts", receipt_body, employee, receipt_key).json()
        undamaged = {**receipt_body, "lines": [{**receipt_body["lines"][0], "damagedMilli": 0}]}
        assert receipt.json() == write(order + "/receipts", undamaged, employee, receipt_key).json()
        assert write(order + "/receipts", receipt_body, employee).status_code == 409
        assert client.get(base + item, headers=owner).json()["stockMilli"] == 0
        approval = "/receipts/" + receipt.json()["id"] + "/approve"
        assert write(approval, {}, employee).status_code == 403
        assert write(approval, {}).json()["orderStatus"] == "partial"
        assert write(approval, {}).status_code == 200
        assert client.get(base + item, headers=owner).json()["stockMilli"] == 8000
        assert client.get(base + order, headers=employee).json()["items"][0]["pendingMilli"] == 4000
        damaged_only = write(order + "/receipts", {
            "shipmentRef": "QA-toda-dañada",
            "lines": [{"productId": product, "quantityMilli": 8000, "damagedMilli": 8000}],
        }, employee)
        assert damaged_only.status_code == 201
        damaged_id = damaged_only.json()["id"]
        assert write(f"/receipts/{damaged_id}/approve", {}).json()["orderStatus"] == "partial"
        assert client.get(base + item, headers=owner).json()["stockMilli"] == 8000
        assert client.get(base + order, headers=employee).json()["items"][0]["pendingMilli"] == 4000
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            assert conn.execute("SELECT count(*) FROM inventory_movements WHERE receipt_id=%s", (damaged_id,)).fetchone() == (0,)
        excess_body = {**receipt_body, "shipmentRef": "QA-2"}
        excess = write(order + "/receipts", excess_body, employee)
        assert excess.status_code == 201
        excess_path = "/receipts/" + excess.json()["id"] + "/approve"
        assert write(excess_path, {}).json()["detail"]["code"] == "EXCESS_REASON_REQUIRED"
        assert client.get(base + item, headers=owner).json()["stockMilli"] == 8000
        assert write(excess_path, {"excessReason": "El dueño acepta el excedente"}).json()["orderStatus"] == "received"
        assert client.get(base + item, headers=owner).json()["stockMilli"] == 16000
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            next_product = str(conn.execute(
                """INSERT INTO products (tenant_id, name, unit, price_cents, stock_milli)
                   VALUES (%s, 'Frijol', 'kg', 200, 2147483647) RETURNING id""", (tenant,),
            ).fetchone()[0])
            if next_product < product:
                # Make the overflow the second product in deterministic lock order.
                conn.execute("UPDATE products SET stock_milli = %s WHERE id = %s", (2147483000, product))
                conn.execute("UPDATE products SET stock_milli = %s WHERE id = %s", (1000, next_product))
        lower, higher = sorted((product, next_product))
        before_lower = client.get(base + "/products/" + lower, headers=owner).json()["stockMilli"]
        rollback_lines = [{"productId": pid, "quantityMilli": 1000} for pid in (lower, higher)]
        rollback_order = "/orders/" + write("/orders", {"supplier": "Prueba atómica", "lines": rollback_lines}).json()["id"]
        assert write(rollback_order + "/issue", {}).status_code == 200
        rollback = write(rollback_order + "/receipts", {"shipmentRef": "QA-atómica", "lines": rollback_lines})
        assert rollback.status_code == 201
        assert write("/receipts/" + rollback.json()["id"] + "/approve", {}).status_code == 422
        assert client.get(base + "/products/" + lower, headers=owner).json()["stockMilli"] == before_lower
        assert client.get(base + rollback_order, headers=owner).json()["receipts"][0]["status"] == "awaiting_approval"
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE memberships SET can_inventory = false WHERE tenant_id = %s AND user_id = %s",
                         (tenant, employee_id))
        assert write(item + "/operations", body, employee, retry_key).status_code == 403
        assert client.get(base.replace(tenant, str(uuid.uuid4())), headers=owner).status_code == 403
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute(
                """INSERT INTO products (tenant_id, name, unit, price_cents, stock_milli)
                   SELECT %s, 'Artículo ' || to_char(i, 'FM0000'), 'pieza', 100, 1000
                   FROM generate_series(1, 2000) AS i""", (tenant,),
            )
        page1 = client.get(base, headers=owner, params={"q": " articulo  ", "limit": 50}).json()
        page2 = client.get(base, headers=owner, params={"q": " articulo  ", "limit": 50, "offset": 50}).json()
        assert page1["total"] == 2000 and page1["items"][0]["name"] == "Artículo 0001"
        assert page2["items"][0]["name"] == "Artículo 0051"
        assert page2["counts"] == page1["counts"]


def test_pg_codi_verified_payment_retry_and_stock_shortage(migrated_dsn, pg_cluster):
    import psycopg

    from server.owner_phone import PhoneSettings
    from server.pey import PeyClient
    from server.tests.conftest import TEST_SECRET, sign_webhook

    requests = []
    paid_transactions = []

    def fake_pey(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={
                "id": f"SIMULADO-{len(requests)}", "qrImage": "YWJj",
            })
        return httpx.Response(200, json={"items": paid_transactions})

    inbox = []
    tenant_id = uuid.uuid4()
    env = {
        **_prod_env(migrated_dsn),
        "ABARPAY_PG_CODI_TENANT_ID": str(tenant_id),
        "ABARPAY_PG_PEY_WEBHOOK_SECRET": TEST_SECRET,
        "ABARPAY_INVENTORY_V2": "1",
    }
    fake = PeyClient("SIMULADO", transport=httpx.MockTransport(fake_pey))
    app = create_production_app(
        env=env,
        phone_settings=PhoneSettings(secrets.token_bytes(32), lambda _, code: inbox.append(code)),
        pey_client=fake,
    )
    with TestClient(app) as client:
        private, public = _make_device_key()
        start = client.post("/api/auth/owner/phone/start", json={
            "phone": "5512340017", "deviceId": str(uuid.uuid4()), "publicKey": public,
        })
        challenge = start.json()["challengeId"]
        verified = client.post("/api/auth/owner/phone/verify", json={
            "challengeId": challenge,
            "signature": sign_device(private, "abarpay-owner-enroll:" + challenge),
            "code": inbox[-1],
        })
        headers = {"Authorization": "Bearer " + verified.json()["accessToken"]}
        actor = client.get("/api/me/memberships", headers=headers).json()["actorId"]
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("INSERT INTO tenants (id, slug, name, status) VALUES (%s, 'codi-qa', 'CoDi QA', 'active')", (tenant_id,))
            conn.execute("INSERT INTO stores (tenant_id, name) VALUES (%s, 'CoDi QA')", (tenant_id,))
            conn.execute(
                "INSERT INTO memberships (tenant_id, user_id, role, can_sell) VALUES (%s, %s, 'owner', true)",
                (tenant_id, actor),
            )
            product = str(conn.execute(
                """INSERT INTO products (tenant_id, name, unit, price_cents, stock_milli)
                   VALUES (%s, 'Cuaderno', 'pieza', 1800, 1000) RETURNING id""",
                (tenant_id,),
            ).fetchone()[0])

        base = f"/api/owner/pos/{tenant_id}"
        codi = base + "/codi"
        intent = {"items": [{"productId": product, "qtyMilli": 1000}], "expectedTotalCents": 1800}
        charge_headers = {**headers, "Idempotency-Key": str(uuid.uuid4())}
        assert client.get(codi, headers=headers).json()["available"] is True
        opened = client.post(codi, headers=charge_headers, json=intent)
        assert opened.status_code == 200, opened.text
        sale = opened.json()
        assert (sale["status"], sale["chargedCents"], sale["totalCents"]) == ("pending", 1, 1800)
        assert client.post(codi, headers=charge_headers, json=intent).json() == sale
        assert client.post(codi, headers=charge_headers, json={**intent, "expectedTotalCents": 1700}).status_code == 409
        sent = json.loads(requests[0].content)
        assert sent["amount"] == 0.01 and "bankAccountId" not in sent
        assert sent["expiration"] >= 360
        assert len(requests) == 1
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            assert conn.execute("""SELECT s.codi_provenance,c.status,c.reason FROM sales s
                                   JOIN sale_items i ON (i.tenant_id,i.sale_id)=(s.tenant_id,s.id)
                                   JOIN sale_item_costs c ON (c.tenant_id,c.sale_item_id)=(i.tenant_id,i.id)
                                   WHERE s.id=%s""", (sale["saleId"],)).fetchone() == ("demo", "unknown", "unpriced_stock")

        cash = client.post(base + "/sales", headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                           json={**intent, "cashReceivedCents": 1800})
        assert cash.status_code == 200, cash.text

        def deliver(event_id, transaction, amount, *, bank=None, valid=True):
            event = {
                "type": "codi.qr.payment_received", "codiQrId": sale["qrId"],
                "transactionId": transaction, "amount": amount,
            }
            if bank is not None:
                event["bankAccountId"] = bank
            body, signed = sign_webhook(event, event_id)
            if not valid:
                signed["webhook-signature"] = "v1,AAAA"
            return client.post("/webhooks/pey", content=body, headers=signed)

        assert deliver("bad-sig", "tx-bad", 0.01, valid=False).status_code == 401
        assert deliver("wrong-amount", "tx-wrong", 0.02).json()["outcome"] == "amount_mismatch"
        paid_transactions.extend([
            {"id": "tx-pending", "amount": 0.01, "status": "PENDING"},
            {"id": "tx-paid", "amount": 0.01, "status": "PAID"},
        ])
        status = client.get(codi + "/" + sale["saleId"], headers=headers).json()
        assert status["status"] == "paid_pey" and status["chargedCents"] == 1
        assert deliver("duplicate", "tx-paid", 0.01).json()["outcome"] == "duplicate_transaction"
        assert deliver("duplicate", "tx-paid", 0.01).json()["outcome"] == "duplicate"
        assert deliver("extra", "tx-extra", 0.01).json()["outcome"] == "extra_payment"

        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            assert conn.execute("SELECT stock_milli FROM products WHERE id = %s", (product,)).fetchone() == (-1000,)
            assert conn.execute(
                "SELECT reason, delta_milli FROM inventory_movements WHERE sale_id = %s", (sale["saleId"],)
            ).fetchall() == [("sale_oversell", -1000)]
            assert conn.execute(
                "SELECT tx_id FROM payments WHERE sale_id = %s AND applied", (sale["saleId"],)
            ).fetchall() == [("tx-paid",)]
            assert conn.execute(
                "SELECT count(*) FROM payments WHERE tx_id = 'tx-pending'"
            ).fetchone() == (0,)
        # A separately signed exact payment can settle via the webhook alone.
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE products SET stock_milli = 1000 WHERE id = %s", (product,))
        second = client.post(codi, headers={**headers, "Idempotency-Key": str(uuid.uuid4())}, json=intent)
        assert second.status_code == 200, second.text
        sale = second.json()
        assert deliver("exact", "tx-exact", 0.01).json()["outcome"] == "applied"
        # A previously created explicit-account charge retains its bank check.
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE sales SET pey_bank_account_id = 'SIMULADO' WHERE id = %s", (sale["saleId"],))
        assert deliver("wrong-legacy", "tx-other", 0.01, bank="OTRO").status_code == 404
        assert deliver("missing-legacy", "tx-other", 0.01).status_code == 404
        assert deliver("right-legacy", "tx-other", 0.01, bank="SIMULADO").json()["outcome"] == "extra_payment"
        assert client.get(codi + "/" + sale["saleId"], headers=headers).json()["status"] == "paid_pey"
    fake.close()


def test_pg_landing_preserves_interest_retry(migrated_dsn):
    app = create_production_app(
        env=_prod_env(migrated_dsn), auth_config=prod_config(), validator=build_validator(),
    )
    with TestClient(app) as client:
        assert "Abarpay" in client.get("/").text
        assert client.get("/empezar").status_code == 200
        form = {"interest": "control", "interestId": uuid.uuid4().hex, "utm_source": "SIMULADO"}
        path = "/api/landing/interest"
        assert client.post(path, data=form).json()["duplicate"] is False
        assert client.post(path, data=form).json()["duplicate"] is True
        assert client.post(path, data={**form, "interest": "apk"}).status_code == 409


def test_private_owner_enrollment_consumes_code_and_recovers_device(migrated_dsn, pg_cluster):
    import psycopg

    from server.identity import sha256_hex

    code, expired = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        tenant, _, user = conn.execute(
            "SELECT * FROM signup_tenant('phone', %s, '', 'Dueño QA', %s, 'Demo QA', 'Demo QA', 'America/Mexico_City')",
            (str(uuid.uuid4()), "private-" + uuid.uuid4().hex),
        ).fetchone()
        for value, minutes in ((code, 15), (expired, -1)):
            conn.execute(
                """INSERT INTO owner_auth.private_enrollments (code_hash, user_id, expires_at)
                   VALUES (%s, %s, now() + %s * interval '1 minute')""",
                (sha256_hex(value), user, minutes),
            )

    app = create_production_app(env={**_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private"})
    with TestClient(app) as client:
        assert client.get("/api/auth/owner/enrollment").json() == {"private": True}
        private, public = _make_device_key()
        device = str(uuid.uuid4())

        def redeem(value, signing_key=private):
            signature = sign_device(signing_key, f"abarpay-owner-private:{device}:{sha256_hex(value)}")
            return client.post("/api/auth/owner/private/redeem", json={
                "deviceId": device, "publicKey": public, "enrollmentCode": value, "signature": signature,
            })

        other_key, _ = _make_device_key()
        assert client.post("/api/auth/owner/phone/start", json={
            "deviceId": device, "publicKey": public, "phone": "5512340001",
        }).status_code == 404
        assert redeem(expired).status_code == 401
        assert redeem(code, other_key).status_code == 401
        first = redeem(code)
        assert first.status_code == 200
        assert redeem(code).status_code == 401
        challenge = client.post("/api/auth/owner/device/start", json={"deviceId": device}).json()["challengeId"]
        signed = client.post("/api/auth/owner/device/verify", json={
            "challengeId": challenge, "signature": sign_device(private, "abarpay-owner-signin:" + challenge),
        })
        assert signed.status_code == 200
        headers = {"Authorization": "Bearer " + signed.json()["accessToken"]}
        memberships = client.get("/api/me/memberships", headers=headers).json()["items"]
        assert [(m["tenantId"], m["role"]) for m in memberships] == [(str(tenant), "owner")]
        assert client.post("/api/signup", headers=headers, json={"name": "QA", "storeName": "Otra"}).status_code == 403


def test_console_close_private_invites_and_management_two_tenants(migrated_dsn, pg_cluster, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from hashlib import sha256
    from zoneinfo import ZoneInfo

    import psycopg

    from server.pey import PeyClient
    from server.tests.conftest import TEST_SECRET, sign_webhook

    webhook_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    fixtures = []
    app_keys = {}
    for label in ("Aurora", "Beta"):
        owner_code = secrets.token_urlsafe(32)
        configuration = uuid.uuid4()
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            tenant, _, owner = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')",
                (str(uuid.uuid4()), label, uuid.uuid4().hex, label, label),
            ).fetchone()
            conn.execute(
                """INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                   VALUES (%s,%s,now()+interval '10 minutes')""",
                (sha256(owner_code.encode()).hexdigest(), owner),
            )
            product = conn.execute(
                """INSERT INTO products(tenant_id,name,unit,price_cents,stock_milli)
                   VALUES (%s,%s,'pieza',1800,5000) RETURNING id""", (tenant, label),
            ).fetchone()[0]
        fixtures.append((str(tenant), str(configuration), str(product), owner_code))
        app_keys[label] = []
    staff_password = secrets.token_urlsafe(20)
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_EMAIL", "staff@example.test")
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_PASSWORD", staff_password)

    def provider(key):
        label = key.removeprefix("SIMULADO-")
        def receive(request):
            app_keys[label].append(json.loads(request.content))
            return httpx.Response(201, json={"id": f"QR-{label}-{len(app_keys[label])}", "qrImage": "YWJj"})
        return PeyClient(key, transport=httpx.MockTransport(receive))

    monkeypatch.setattr("server.runtime.PeyClient", provider)
    mappings = [
        {"tenantId": tenant, "id": config, "apiKey": "SIMULADO-" + label, "webhookSecret": secret}
        for (tenant, config, _, _), label, secret in zip(fixtures, ("Aurora", "Beta"), (TEST_SECRET, webhook_secret))
    ]
    mappings[0]["verifiedAccountLast4"] = "1234"
    app = create_production_app(env={
        **_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private",
        "ABARPAY_PG_CODI_CONFIGURATIONS": json.dumps(mappings),
        "ABARPAY_PLATFORM_DB": str(tmp_path / "platform.db"),
        "ABARPAY_INVENTORY_V2": "1", "ABARPAY_INVENTORY_RECEIVING": "1",
    })

    def signed_enrollment(client, role, code):
        key, public = _make_device_key()
        device = str(uuid.uuid4())
        digest = sha256(code.encode()).hexdigest()
        path = "/api/auth/owner/private/redeem" if role == "owner" else "/api/employee-enrollment/redeem"
        body = {"deviceId": device, "publicKey": public, "enrollmentCode": code,
                "signature": sign_device(key, f"abarpay-{role}-private:{device}:{digest}")}
        response = client.post(path, json=body)
        return response, key, device, body

    invite_path = "/api/employee-enrollment/invitations"
    with (TestClient(app, base_url="https://testserver") as a,
          TestClient(app, base_url="https://testserver") as b,
          TestClient(app, base_url="https://testserver") as employee,
          TestClient(app, base_url="https://testserver") as staff):
        browser_owners = []
        for client, (tenant, _, _, code) in zip((a, b), fixtures):
            session, key, device, _ = signed_enrollment(client, "owner", code)
            assert session.status_code == 200, session.text
            auth = {"Authorization": "Bearer " + session.json()["accessToken"]}
            challenge = client.post("/api/auth/challenge", json={"intent": "browser_login"})
            qr = parse_qr(challenge.json()["qr"])
            message = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant])
            approved = client.post(f"/api/auth/challenge/{qr['id']}/approve", headers=auth, json={
                "deviceSignature": sign_device(key, message), "deviceId": device, "code": qr["code"], "tenantId": tenant,
            })
            assert approved.status_code == 200, approved.text
            confirmed = client.post(f"/api/auth/challenge/{qr['id']}/exchange")
            assert confirmed.status_code == 200, confirmed.text
            browser_owners.append((auth, {"X-CSRF-Token": confirmed.json()["csrfToken"]}))

        _, a_csrf = browser_owners[0]
        _, b_csrf = browser_owners[1]
        invitation = a.post(invite_path, headers=a_csrf, json={"name": "Empleado A", "canSell": True, "canInventory": True})
        assert invitation.status_code == 201, invitation.text
        invite = invitation.json()
        assert b.get(invite_path).json() == {"items": []}
        assert b.delete(invite_path + "/" + invite["id"], headers=b_csrf).status_code == 404
        assert employee.post("/api/employee-enrollment/preview", json={
            "enrollmentCode": invite["token"],
        }).json()["private"]
        joined, _, _, redeem_body = signed_enrollment(employee, "employee", invite["token"])
        assert joined.status_code == 200, joined.text
        assert employee.post("/api/employee-enrollment/redeem", json=redeem_body).status_code == 200
        assert signed_enrollment(employee, "employee", invite["token"])[0].status_code == 401
        employee_auth = {"Authorization": "Bearer " + joined.json()["accessToken"]}
        first_member = employee.get("/api/me/memberships", headers=employee_auth).json()
        memberships = first_member["items"]
        assert [(m["tenantId"], m["role"], m["canSell"]) for m in memberships] == [(fixtures[0][0], "employee", True)]
        assert a.get(invite_path).json()["items"][0]["status"] == "accepted"
        other = b.post(invite_path, headers=b_csrf, json={"name": "Revocado"}).json()
        assert b.delete(invite_path + "/" + other["id"], headers=b_csrf).status_code == 200
        assert signed_enrollment(employee, "employee", other["token"])[0].status_code == 401

        beta_invite = b.post(invite_path, headers=b_csrf, json={"name": "Empleado B", "canSell": True, "canInventory": True}).json()
        beta_join, _, _, _ = signed_enrollment(employee, "employee", beta_invite["token"])
        assert beta_join.status_code == 200
        beta_auth = {"Authorization": "Bearer " + beta_join.json()["accessToken"]}
        second_member = employee.get("/api/me/memberships", headers=beta_auth).json()
        beta_memberships = second_member["items"]
        assert [m["tenantId"] for m in beta_memberships] == [fixtures[1][0]]
        assert employee.get(f"/api/owner/pos/{fixtures[0][0]}/codi", headers=beta_auth).status_code == 403

        charges = []
        for client, auth, (tenant, _, product, _) in zip((a, b), (employee_auth, beta_auth), fixtures):
            path = f"/api/owner/pos/{tenant}/codi"
            response = client.post(path, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}, json={
                "items": [{"productId": product, "qtyMilli": 1000}], "expectedTotalCents": 1800,
            })
            assert response.status_code == 200, response.text
            charges.append(response.json())
        assert set(app_keys) == {"Aurora", "Beta"} and all(len(v) == 1 for v in app_keys.values())
        assert all("bankAccountId" not in requests[0] for requests in app_keys.values())

        def webhook(qr, index, secret, event):
            payload, headers = sign_webhook({
                "type": "codi.qr.payment_received", "codiQrId": qr,
                "transactionId": "test-tx-" + str(index), "amount": 0.01,
            }, event, secret=secret)
            return staff.post("/webhooks/pey/" + fixtures[index][1], content=payload, headers=headers)

        assert webhook(charges[0]["qrId"], 1, TEST_SECRET, "wrong-key").status_code == 401
        assert webhook(charges[0]["qrId"], 1, webhook_secret, "wrong-tenant").status_code == 404
        assert webhook(charges[0]["qrId"], 0, TEST_SECRET, "correct-a").json()["outcome"] == "applied"
        assert webhook(charges[0]["qrId"], 0, TEST_SECRET, "correct-a").json()["outcome"] == "duplicate"
        assert a.get("/api/owner/overview").json()["codiCollectedCents"] == 1
        beta_pending = b.get("/api/owner/overview").json()
        assert (beta_pending["codiCollectedCents"], beta_pending["codiPendingCount"]) == (0, 1)
        assert webhook(charges[1]["qrId"], 1, webhook_secret, "correct-b").json()["outcome"] == "applied"
        assert b.get("/api/owner/overview").json()["codiCollectedCents"] == 1

        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            for tenant, _, product, _ in fixtures:
                assert conn.execute("SELECT stock_milli FROM products WHERE id=%s", (product,)).fetchone() == (4000,)
                assert conn.execute("SELECT count(*) FROM payments WHERE tenant_id=%s AND applied", (tenant,)).fetchone() == (1,)

        attention = "/api/owner/attention"
        assert staff.get(attention).status_code == 401
        assert employee.get(attention, headers=employee_auth).status_code in (401, 403)
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            older = conn.execute(
                """INSERT INTO sales (tenant_id, store_id, employee_id, status, payment_method,
                                      total_cents, charged_cents, created_at)
                   SELECT s.tenant_id,s.id,%s,'por_conciliar','pey',1800,1,
                          now() - n * interval '1 day'
                   FROM stores s CROSS JOIN generate_series(1, 6) n WHERE s.tenant_id=%s
                   RETURNING id""", (first_member["actorId"], fixtures[0][0]),
            ).fetchall()
            open_qr, expired_qr = [conn.execute(
                """INSERT INTO sales (tenant_id, store_id, employee_id, status, payment_method,
                                      total_cents, charged_cents, created_at, expires_at)
                   SELECT tenant_id,id,%s,'pending','pey',1800,1,
                          now() - interval '1 day', now() + %s * interval '1 minute'
                   FROM stores WHERE tenant_id=%s RETURNING id""",
                (first_member["actorId"], minutes, fixtures[0][0]),
            ).fetchone()[0] for minutes in (2, -2)]
        queue = a.get(attention).json()
        assert queue["codiReview"]["count"] == 6
        assert [item["id"] for item in queue["codiReview"]["items"]] == [str(row[0]) for row in older[::-1][:5]]
        assert queue["codiPending"]["count"] == 1
        assert queue["codiPending"]["items"][0]["id"] == str(open_qr)
        assert all(group["count"] == 0 for group in b.get(attention).json().values())
        review = a.get("/api/sales?attention=por_conciliar&limit=5").json()
        assert review["hasMore"] and [row["saleId"] for row in review["items"]] == [
            item["id"] for item in queue["codiReview"]["items"]
        ]
        assert [item["saleId"] for item in a.get("/api/sales?attention=en_espera").json()["items"]] == [str(open_qr)]
        assert b.get(f"/api/owner/support/sales/{expired_qr}").status_code == 404
        assert a.get("/api/owner/support/sales/bad-id").status_code == 422
        assert a.get("/api/owner/overview").json()["codiReviewCount"] == 0

        cash_day = datetime.now(ZoneInfo("America/Mexico_City")).date()
        midnight = datetime.combine(cash_day, datetime.min.time(), ZoneInfo("America/Mexico_City"))
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            for when, cents in [(midnight - timedelta(seconds=1), 500), (midnight + timedelta(seconds=1), 800)]:
                conn.execute("""
                    INSERT INTO sales (tenant_id,store_id,employee_id,status,payment_method,total_cents,charged_cents,paid_at)
                    SELECT tenant_id,id,%s,'paid_cash','cash',%s,%s,%s FROM stores WHERE tenant_id=%s
                """, (first_member["actorId"], cents, cents, when, fixtures[0][0]))
        report_path = "/api/owner/closing-report"
        cash_filter = {"start": cash_day.isoformat(), "end": cash_day.isoformat(),
                       "method": "cash", "employee": first_member["actorId"]}
        assert a.get("/api/owner/overview").json()["cashSalesCents"] == 800
        report = a.get(report_path, params=cash_filter)
        assert report.status_code == 200, report.text
        assert report.json()["totals"] == {"cash": 800, "codi": 0, "charge": 0, "payment": 0}
        assert report.json()["receivingAccountLabel"] == "Cuenta •••• 1234"
        assert report.json()["count"] == 1
        assert b.get(report_path, params=cash_filter).json()["count"] == 0
        assert b.get(report_path).json()["receivingAccountLabel"] is None
        csv_report = a.get(report_path, params={**cash_filter, "output": "csv"})
        assert csv_report.headers["content-type"].startswith("text/csv")
        assert "Total Efectivo,,,,800" in csv_report.text
        assert a.get(report_path, params={"start": "2000-01-01", "end": "2000-02-15"}).status_code == 422

        orders = "/api/owner/purchases/orders"
        tasks = "/api/owner/tasks"
        settings = "/api/owner/settings"
        tickets = "/api/owner/support/tickets"

        def write(client, path, data, csrf, key=None):
            return client.post(path, json=data, headers={**csrf, "Idempotency-Key": key or str(uuid.uuid4())})

        customers = "/api/owner/fiado/customers"
        customer = write(a, customers, {"name": "Cuenta QA"}, a_csrf).json()["id"]
        detail = f"{customers}/{customer}"
        for kind, cents in [("charge", 1250), ("payment", 250)]:
            assert write(a, detail + "/entries", {"kind": kind, "amountCents": cents, "note": "QA"}, a_csrf).status_code == 200
        assert a.get(report_path, params={"method": "fiado"}).json()["totals"] == {
            "cash": 0, "codi": 0, "charge": 1250, "payment": 250,
        }
        assert write(a, detail + "/reminders", {}, a_csrf).status_code == 409
        contact = {"phone": "5512340010", "remindersConsent": True}
        assert b.patch(detail + "/contact", json=contact, headers=b_csrf).status_code == 404
        assert a.patch(detail + "/contact", json=contact, headers=a_csrf).json()["phone"] == "+525512340010"
        reminder_key = str(uuid.uuid4())
        reminder = write(a, detail + "/reminders", {}, a_csrf, reminder_key)
        assert reminder.status_code == 200, reminder.text
        assert write(a, detail + "/reminders", {}, a_csrf, reminder_key).json() == reminder.json()
        assert write(b, detail + "/reminders", {}, b_csrf, reminder_key).status_code == 404
        portfolio = a.get("/api/owner/fiado/portfolio", params={"q": "cuenta", "unpaid_days": 7}).json()
        assert portfolio["items"] == [] and portfolio["outstandingCents"] == 1000
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE fiado_entries SET created_at=now()-interval '10 days' WHERE customer_id=%s", (customer,))
            assert conn.execute("SELECT count(*) FROM fiado_reminders WHERE customer_id=%s", (customer,)).fetchone()[0] == 1
        portfolio = a.get("/api/owner/fiado/portfolio", params={"q": "cuenta", "unpaid_days": 7}).json()
        assert portfolio["items"][0]["id"] == customer
        assert set(portfolio["items"][0]) == {"id", "name", "lastPaymentAt"}
        assert b.get("/api/owner/fiado/portfolio").json()["outstandingCents"] == 0

        for index, (owner, other, csrf, other_csrf, auth, user) in enumerate([
            (a, b, a_csrf, b_csrf, employee_auth, first_member["actorId"]),
            (b, a, b_csrf, a_csrf, beta_auth, second_member["actorId"]),
        ]):
            tenant, _, product, _ = fixtures[index]
            other_tenant = fixtures[1-index][0]
            mobile = f"/api/mobile/{tenant}/inventory/v2"
            catalog = "/api/catalog"
            service = owner.post(catalog, headers=csrf, json={
                "name": "Servicio SIMULADO", "unit": "servicio", "kind": "servicio", "priceCents": 1000,
                "category": "Servicios", "durationMinutes": 30, "unlimitedStock": False,
            }).json()
            service_id = service["id"]
            assert (service["kind"], service["unlimitedStock"], service["durationMinutes"]) == ("servicio", True, 30)
            inventory_service = next(item for item in employee.get(mobile, headers=auth).json()["items"] if item["id"] == service_id)
            assert not inventory_service["tracked"]
            sale = write(employee, f"/api/owner/pos/{tenant}/sales", {
                "items": [{"productId": service_id, "qtyMilli": 1000}],
                "expectedTotalCents": 1000, "cashReceivedCents": 1000,
            }, auth)
            assert sale.status_code == 200, sale.text
            dish = owner.post(catalog, headers=csrf, json={
                "name": "Platillo SIMULADO", "kind": "platillo", "unit": "porción", "priceCents": 2550,
                "durationMinutes": 12, "category": "Comida",
            }).json()
            assert dish["kind"] == "platillo" and dish["unlimitedStock"] and dish["category"] == "Comida"
            with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
                assert conn.execute("SELECT stock_milli FROM products WHERE id=%s", (service_id,)).fetchone() == (0,)
                assert conn.execute("SELECT count(*) FROM inventory_movements WHERE sale_id=%s",
                                    (sale.json()["saleId"],)).fetchone() == (0,)
            measured = owner.post(catalog, headers=csrf, json={
                "name": "Grano SIMULADO", "kind": "producto", "unit": "kg", "priceCents": 5000,
                "lowStockMilli": 500, "stockMilli": 1250, "category": "Granel",
            }).json()
            measured_id = measured["id"]
            assert measured["stockMilli"] == 1250
            assert owner.patch(catalog + "/" + measured_id, headers=csrf, json={
                "name": "Grano SIMULADO", "unit": "kg", "priceCents": 5000, "lowStockMilli": 1500,
            }).json()["lowStockMilli"] == 1500
            low = employee.get(mobile, headers=auth, params={"status": "low", "category": "Granel"}).json()
            assert [(item["id"], item["minimumMilli"]) for item in low["items"]] == [(measured_id, 1500)]
            count = write(employee, f"{mobile}/products/{measured_id}/operations", {
                "kind": "count", "quantityMilli": 975, "expectedRevision": low["items"][0]["stockRevision"],
            }, auth)
            assert count.status_code == 200 and count.json()["stockMilli"] == 975
            assert measured_id not in [item["id"] for item in other.get(catalog).json()["items"]]
            own_order = write(owner, orders, {
                "supplier": f"Proveedor {index}", "lines": [
                    {"productId": product, "quantityMilli": 12000, "unitCostCents": 300},
                ],
            }, csrf)
            assert own_order.status_code == 201, own_order.text
            order_id = own_order.json()["id"]
            order = orders + "/" + order_id
            assert other.get(order).status_code == 404
            assert other.post(order + "/issue", headers=other_csrf).status_code == 404
            assert owner.post(order + "/issue", headers=csrf).status_code == 200
            remote_order = employee.get(mobile + "/orders/" + order_id, headers=auth)
            assert "unitCostCents" not in remote_order.json()["items"][0]
            shipment_path = mobile + "/orders/" + order_id + "/receipts"
            detail = {"productId": product, "quantityMilli": 8000, "damagedMilli": 1000}
            body = {"shipmentRef": f"Paquete {index}", "lines": [detail]}
            assert write(employee, shipment_path, {**body, "lines": [{**detail, "damagedMilli": 9000}]}, auth).status_code == 422
            assert write(employee, shipment_path, {**body, "lines": [{**detail, "damagedMilli": 500}]}, auth).status_code == 422
            shipment_key = str(uuid.uuid4())
            shipment = write(employee, shipment_path, body, auth, shipment_key)
            assert shipment.status_code == 201, shipment.text
            assert write(employee, shipment_path, body, auth, shipment_key).json() == shipment.json()
            mismatch = write(employee, shipment_path, {**body, "lines": [{**detail, "damagedMilli": 2000}]}, auth, shipment_key)
            assert mismatch.status_code == 409 and mismatch.json()["code"] == "IDEMPOTENCY_MISMATCH"
            assert owner.patch(catalog + "/" + product, headers=csrf, json={
                "name": "SIMULADO", "unit": "pieza", "priceCents": 1800, "unlimitedStock": True,
            }).status_code == 409
            receipt = shipment.json()["id"]
            assert owner.get(attention).json()["receipts"]["count"] == 1
            assert other.get(attention).json()["receipts"]["count"] == 0
            pending = owner.get("/api/owner/purchases/pending-receipts").json()
            assert [(item["id"], item["orderId"]) for item in pending["items"]] == [(receipt, order_id)]
            assert other.get("/api/owner/purchases/pending-receipts").json()["items"] == []
            approve = "/api/owner/purchases/receipts/" + receipt + "/approve"
            assert write(other, approve, {}, other_csrf).status_code == 404
            assert write(employee, mobile + "/receipts/" + receipt + "/approve", {}, auth).status_code == 403
            key = str(uuid.uuid4())
            approved = write(owner, approve, {}, csrf, key)
            assert approved.status_code == 200, approved.text
            assert approved.json()["orderStatus"] == "partial"
            assert write(owner, approve, {}, csrf, key).json() == approved.json()
            assert write(owner, approve, {}, csrf).status_code == 200
            assert owner.get(attention).json()["receipts"] == {"count": 0, "items": []}
            detail_view = owner.get(order).json()
            line = detail_view["items"][0]
            assert (line["receivedMilli"], line["damagedMilli"], line["pendingMilli"], line["unitCostCents"]) == (7000, 1000, 5000, 300)
            assert detail_view["receipts"][0]["lines"] == [{**detail, "acceptedMilli": 7000}]
            with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
                assert conn.execute("SELECT stock_milli FROM products WHERE id=%s", (product,)).fetchone() == (11000,)
                assert conn.execute("SELECT delta_milli FROM inventory_movements WHERE receipt_id=%s", (receipt,)).fetchall() == [(7000,)]

            followup = "/api/owner/purchases/follow-up"
            assert order_id in [item["id"] for item in owner.get(followup).json()["items"]]
            assert order_id not in [item["id"] for item in other.get(followup).json()["items"]]
            assert owner.get(followup, params={"state": "stalled"}).json()["items"] == []
            with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
                conn.execute("UPDATE purchase_orders SET created_at=now()-interval '8 days',issued_at=now()-interval '8 days' WHERE id=%s", (order_id,))
                conn.execute("UPDATE receipts SET created_at=now()-interval '8 days' WHERE id=%s", (receipt,))
            assert owner.get(followup, params={"state": "stalled"}).json()["items"][0]["id"] == order_id

            task = write(owner, tasks, {"title": f"Contar {index}", "employeeId": user}, csrf)
            assert task.status_code == 200, task.text
            task_id = task.json()["id"]
            assert other.patch(tasks + "/" + task_id, json={"title": "Intruso"}, headers=other_csrf).status_code == 404
            assert employee.get(f"/api/employee/{tenant}/tasks", headers=auth).json()["items"][0]["id"] == task_id
            assert employee.get(f"/api/employee/{other_tenant}/tasks", headers=auth).status_code == 403
            assert owner.patch(tasks + "/" + task_id, headers=csrf, json={
                "title": f"Contar {index}", "employeeId": user, "active": False,
            }).status_code == 200
            assert employee.get(f"/api/employee/{tenant}/tasks", headers=auth).json()["items"] == []

            sale = charges[index]["saleId"]
            trace = "/api/owner/support/sales/" + sale
            assert owner.get(trace).json()["webhooks"][0]["outcome"] == "applied"
            assert other.get(trace).status_code == 404
            assert write(other, tickets, {"saleId": sale, "note": "Otro comercio"}, other_csrf).status_code == 404
            ticket = write(owner, tickets, {"saleId": sale, "note": "Consulta de prueba"}, csrf).json()["id"]
            resolution = tickets + "/" + ticket + "/resolve"
            assert write(other, resolution, {"resolution": "Otra tienda"}, other_csrf).status_code == 404
            assert write(owner, resolution, {"resolution": "Verificado"}, csrf).json()["status"] == "resolved"

            prior_profile = other.get(settings).json()
            profile = owner.patch(settings, headers=csrf, json={"name": f"Perfil {index}", "businessType": "Papelería"})
            assert profile.status_code == 200 and profile.json()["name"] == f"Perfil {index}"
            assert other.get(settings).json() == prior_profile

            lease = employee.post(f"/api/owner/pos/{tenant}/offline-lease", headers=auth)
            assert lease.status_code == 200, lease.text
            replace = invite_path + "/replacement/" + user
            assert other.post(replace, headers=other_csrf).status_code == 404
            replacement = owner.post(replace, headers=csrf)
            assert replacement.status_code == 201, replacement.text
            assert employee.get("/api/me/memberships", headers=auth).status_code == 200
            new_device, _, _, retry = signed_enrollment(employee, "employee", replacement.json()["token"])
            assert new_device.status_code == 200, new_device.text
            assert employee.get("/api/me/memberships", headers=auth).status_code == 401
            recovered = employee.post("/api/employee-enrollment/redeem", json=retry)
            assert recovered.status_code == 200
            new_auth = {"Authorization": "Bearer " + recovered.json()["accessToken"]}
            assert employee.get("/api/me/memberships", headers=new_auth).json()["actorId"] == user
            old_lease = lease.json()
            rejected = write(employee, f"/api/owner/pos/{tenant}/offline-sales", {
                "leaseId": old_lease["leaseId"], "occurredAt": old_lease["issuedAt"],
                "items": [{"productId": product, "qtyMilli": 1000}],
                "expectedTotalCents": 1800, "cashReceivedCents": 1800,
            }, new_auth)
            assert rejected.status_code == 403

        mgmt = "/api/platform/management/tenants"
        assert a.get(mgmt).status_code == 401
        login = staff.post("/api/platform/auth/login", json={"email": "staff@example.test", "password": staff_password})
        assert login.status_code == 200, login.text
        updated = staff.post("/api/platform/auth/password", json={
            "currentPassword": staff_password, "newPassword": secrets.token_urlsafe(24),
        })
        assert updated.status_code == 200, updated.text
        queue_ticket = write(a, tickets, {"saleId": charges[0]["saleId"], "note": "QA pendiente"}, a_csrf).json()["id"]
        assert a.get(mgmt + f"/{fixtures[0][0]}/support").status_code == 401
        open_a = staff.get(mgmt + f"/{fixtures[0][0]}/support").json()["items"]
        assert [(item["id"], item["saleStatus"]) for item in open_a] == [(queue_ticket, "paid_pey")]
        assert "note" not in open_a[0]
        assert staff.get(mgmt + f"/{fixtures[1][0]}/support").json()["items"] == []
        directory = staff.get(mgmt).json()["items"]
        assert all(any(item["id"] == row[0] and item["codiConfigured"] and item["ownerEnrolled"] for item in directory) for row in fixtures)
        readiness = {item["id"]: item for item in directory}
        assert readiness[fixtures[0][0]]["openTicketCount"] == 1
        assert readiness[fixtures[1][0]]["openTicketCount"] == 0
        assert all(readiness[row[0]]["employeeLinked"] and readiness[row[0]]["lastVerifiedPaymentAt"] for row in fixtures)
        assert staff.get(mgmt, params={"q": fixtures[1][0]}).json()["items"][0]["id"] == fixtures[1][0]
        origin = {"Origin": "https://testserver"}
        body = {"name": "Comercio aprovisionado", "ownerName": "Dueño QA", "reason": "Alta de prueba"}
        assert write(a, mgmt, body, origin).status_code == 401
        assert write(staff, mgmt, body, {"Origin": "https://other.test"}).status_code == 403
        provision_key = str(uuid.uuid4())
        provision = write(staff, mgmt, body, origin, provision_key)
        assert provision.status_code == 201, provision.text
        assert write(staff, mgmt, body, origin, provision_key).json() == provision.json()
        seeded = provision.json()["id"]
        issuance = staff.post(f"{mgmt}/{seeded}/owner-enrollment", headers=origin, json={"reason": "Vinculación QA"})
        assert issuance.status_code == 200, issuance.text
        assert issuance.headers["cache-control"] == "no-store"
        revoked = staff.request("DELETE", f"{mgmt}/{seeded}/owner-enrollment", headers=origin, json={"reason": "Prueba revocada"})
        assert revoked.json() == {"revoked": True}
        assert signed_enrollment(employee, "owner", issuance.json()["code"])[0].status_code == 401
        issuance = staff.post(f"{mgmt}/{seeded}/owner-enrollment", headers=origin, json={"reason": "Nueva vinculación QA"})
        enrolled, _, _, _ = signed_enrollment(employee, "owner", issuance.json()["code"])
        assert enrolled.status_code == 200, enrolled.text
        assert staff.post(f"{mgmt}/{seeded}/owner-enrollment", headers=origin,
                          json={"reason": "Vinculación repetida"}).status_code == 409
        audit = staff.get(f"{mgmt}/{seeded}/audit").json()["items"]
        assert {entry["action"] for entry in audit} == {"tenant_provisioned", "owner_enrollment_issued", "owner_enrollment_revoked"}


def test_owner_phone_transfer_and_two_staff_recovery(migrated_dsn, pg_cluster, tmp_path, monkeypatch):
    from contextlib import ExitStack

    import psycopg

    from server.identity import sha256_hex
    from server.platform_auth import PlatformAuth

    staff_db = str(tmp_path / "staff.sqlite")
    monkeypatch.setenv("ABARPAY_PLATFORM_DB", staff_db)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    staff = PlatformAuth(staff_db)
    password = secrets.token_urlsafe(24)
    first = staff.create_owner(email="one@example.test", name="QA Uno", password=password)
    invite, _ = staff.invite(email="two@example.test", name="QA Dos", role="admin", actor=first)
    staff.accept_invite(invite, name="QA Dos", password=password)
    app = create_production_app(env={
        **_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private", "ABARPAY_PLATFORM_DB": staff_db,
    })
    base = "/api/auth/owner"
    fixtures = []
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        for name in ("Traslado QA Uno", "Traslado QA Dos"):
            code = secrets.token_urlsafe(32)
            tenant, _, user = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')",
                (str(uuid.uuid4()), name, uuid.uuid4().hex, name, name),
            ).fetchone()
            conn.execute("""INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                            VALUES (%s,%s,now()+interval '10 minutes')""", (sha256_hex(code), user))
            fixtures.append((str(tenant), str(user), code))

    def device():
        key, public = _make_device_key()
        return str(uuid.uuid4()), key, public

    def headers(result):
        assert result.status_code == 200
        return {"Authorization": "Bearer " + result.json()["accessToken"]}

    def sign_in(client, handset):
        device_id, key, _ = handset
        challenge = client.post(base + "/device/start", json={"deviceId": device_id}).json()["challengeId"]
        return client.post(base + "/device/verify", json={
            "challengeId": challenge, "signature": sign_device(key, f"abarpay-owner-signin:{challenge}"),
        })

    def browser_challenge(browser, auth, handset, tenant, *, exchange):
        device_id, key, _ = handset
        created = browser.post("/api/auth/challenge", json={"intent": "browser_login"}).json()
        qr = parse_qr(created["qr"])
        path = "/api/auth/challenge/" + qr["id"]
        payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant])
        approved = browser.post(path + "/approve", json={
            "deviceId": device_id, "tenantId": tenant, "code": qr["code"],
            "deviceSignature": sign_device(key, payload),
        }, headers=auth)
        assert approved.status_code == 200
        if exchange:
            assert browser.post(path + "/exchange").status_code == 200
        return path

    def start(client, handset, recovery=None):
        device_id, key, public = handset
        request_id = str(uuid.uuid4())
        digest = sha256_hex(recovery) if recovery else ""
        body = {
            "requestId": request_id, "deviceId": device_id, "publicKey": public,
            "signature": sign_device(key, f"abarpay-owner-transfer-start:{request_id}:{device_id}:{digest}"),
        }
        if recovery:
            body["recoveryCode"] = recovery
        return client.post(base + "/transfer/start", json=body), request_id

    def redeem(client, request_id, key):
        return client.post(f"{base}/transfer/{request_id}/redeem", json={
            "signature": sign_device(key, f"abarpay-owner-transfer-redeem:{request_id}"),
        })

    def assert_owner(client, auth, tenant, user):
        identity = client.get("/api/me/memberships", headers=auth)
        assert identity.status_code == 200
        body = identity.json()
        assert body["actorId"] == user
        assert [(row["tenantId"], row["role"]) for row in body["items"]] == [(tenant, "owner")]

    def staff_review(client, tenant, request_id, action, origin="https://testserver"):
        return client.post(f"/api/platform/management/tenants/{tenant}/owner-recovery/{request_id}/{action}",
                           json={"reason": "Revisión QA"}, headers={"Origin": origin})

    with ExitStack() as stack:
        def client():
            return stack.enter_context(TestClient(app, base_url="https://testserver"))

        mobile, one, two = client(), client(), client()
        for person, email in ((one, "one@example.test"), (two, "two@example.test")):
            login = person.post("/api/platform/auth/login", json={"email": email, "password": password})
            assert login.status_code == 200
        for index, (tenant, user, initial_code) in enumerate(fixtures):
            other = fixtures[1 - index][0]
            old = device()
            enroll = mobile.post(base + "/private/redeem", json={
                "deviceId": old[0], "publicKey": old[2], "enrollmentCode": initial_code,
                "signature": sign_device(old[1], f"abarpay-owner-private:{old[0]}:{sha256_hex(initial_code)}"),
                "includeRecoveryCode": True,
            })
            old_auth = headers(enroll)
            evidence = enroll.json()["recoveryCode"]
            assert enroll.headers["cache-control"] == "no-store"
            assert start(mobile, device(), initial_code)[0].status_code == 403
            assert start(mobile, device(), secrets.token_urlsafe(32))[0].status_code == 403
            old_browser, outstanding = client(), client()
            browser_challenge(old_browser, old_auth, old, tenant, exchange=True)
            pending = browser_challenge(outstanding, old_auth, old, tenant, exchange=False)
            new = device()
            created, transfer = start(mobile, new)
            assert created.status_code == 200
            assert redeem(mobile, transfer, new[1]).status_code == 409
            for business, expected in ((other, 403), (tenant, 200)):
                approval = mobile.post(f"{base}/transfer/{transfer}/approve", headers=old_auth, json={
                    "tenantId": business,
                    "signature": sign_device(old[1], f"abarpay-owner-transfer-approve:{transfer}:{business}"),
                })
                assert approval.status_code == expected
            assert_owner(mobile, old_auth, tenant, user)
            assert redeem(mobile, transfer, old[1]).status_code == 404
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: redeem(mobile, transfer, new[1]), range(2)))
            assert sorted(r.status_code for r in results) == [200, 409]
            new_auth = headers(next(r for r in results if r.status_code == 200))
            assert_owner(mobile, new_auth, tenant, user)
            assert mobile.get("/api/me/memberships", headers=old_auth).status_code == 401
            assert sign_in(mobile, old).status_code == 401
            assert old_browser.get("/api/tenant").status_code == 401
            assert outstanding.get(pending).json()["status"] == "denied"
            assert outstanding.post(pending + "/exchange").status_code == 409

            next_phone = device()
            recovered_browser, recovered_outstanding = client(), client()
            browser_challenge(recovered_browser, new_auth, new, tenant, exchange=True)
            recovery_pending = browser_challenge(recovered_outstanding, new_auth, new, tenant, exchange=False)
            recovery_start, recovery = start(mobile, next_phone, evidence)
            assert recovery_start.status_code == 200
            assert staff_review(one, other, recovery, "verify").status_code == 404
            assert staff_review(one, tenant, recovery, "verify", origin="https://invalid.example").status_code == 403
            assert staff_review(one, tenant, recovery, "approve").status_code == 409
            assert staff_review(one, tenant, recovery, "verify").json()["status"] == "verified"
            assert staff_review(one, tenant, recovery, "approve").status_code == 409
            assert redeem(mobile, recovery, next_phone[1]).status_code == 409
            assert staff_review(two, tenant, recovery, "approve").json()["status"] == "approved"
            assert redeem(mobile, recovery, new[1]).status_code == 404
            assert_owner(mobile, headers(redeem(mobile, recovery, next_phone[1])), tenant, user)
            assert redeem(mobile, recovery, next_phone[1]).status_code == 409
            assert mobile.get("/api/me/memberships", headers=new_auth).status_code == 401
            assert sign_in(mobile, new).status_code == 401
            assert recovered_browser.get("/api/tenant").status_code == 401
            assert recovered_outstanding.get(recovery_pending).json()["status"] == "denied"
            assert_owner(mobile, headers(sign_in(mobile, next_phone)), tenant, user)
            with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
                receipt = conn.execute("""SELECT recovery_hash FROM owner_auth.enrollment_evidence
                                          WHERE user_id=%s""", (user,)).fetchone()[0]
                assert receipt == sha256_hex(evidence)
                approvals = conn.execute("""SELECT staff_id FROM owner_auth.management_audit
                                             WHERE tenant_id=%s AND action LIKE 'owner_recovery_%%'""", (tenant,)).fetchall()
                assert len({row[0] for row in approvals}) == 2


def test_postgres_cash_handover_keeps_late_sales_separate_for_two_businesses(migrated_dsn, pg_cluster, tmp_path):
    from contextlib import ExitStack

    import psycopg

    from server.identity import sha256_hex

    app = create_production_app(env={
        **_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private",
        "ABARPAY_PLATFORM_DB": str(tmp_path / "staff.db"),
    })
    fixtures = []
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        for label in ("Caja Norte SIMULADO", "Caja Sur SIMULADO"):
            tenant, store, user = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')",
                (str(uuid.uuid4()), label, uuid.uuid4().hex, label, label),
            ).fetchone()
            code = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                            VALUES (%s,%s,now()+interval '10 minutes')""", (sha256_hex(code), user))
            fixtures.append((str(tenant), store, user, code))

    def enroll(client, role, code):
        key, public = _make_device_key()
        device = str(uuid.uuid4())
        path = "/api/auth/owner/private/redeem" if role == "owner" else "/api/employee-enrollment/redeem"
        response = client.post(path, json={
            "deviceId": device, "publicKey": public, "enrollmentCode": code,
            "signature": sign_device(key, f"abarpay-{role}-private:{device}:{sha256_hex(code)}"),
        })
        assert response.status_code == 200
        return key, device, {"Authorization": "Bearer " + response.json()["accessToken"]}

    def browser_login(client, tenant, code):
        key, device, auth = enroll(client, "owner", code)
        created = client.post("/api/auth/challenge", json={"intent": "browser_login"}).json()
        qr = parse_qr(created["qr"])
        path = "/api/auth/challenge/" + qr["id"]
        payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant])
        assert client.post(path + "/approve", headers=auth, json={
            "deviceId": device, "tenantId": tenant, "code": qr["code"],
            "deviceSignature": sign_device(key, payload),
        }).status_code == 200
        session = client.post(path + "/exchange")
        assert session.status_code == 200
        return {"X-CSRF-Token": session.json()["csrfToken"]}

    def write(client, path, body, headers, key=None):
        return client.post(path, json=body, headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())})

    with ExitStack() as stack:
        def client():
            return stack.enter_context(TestClient(app, base_url="https://testserver"))

        cashiers = client()
        owners = [client(), client()]
        auths, csrf_tokens, products = [], [], []
        for owner, (tenant, _, _, owner_code) in zip(owners, fixtures):
            csrf = browser_login(owner, tenant, owner_code)
            invite = owner.post("/api/employee-enrollment/invitations", headers=csrf, json={
                "name": "Caja de prueba", "canSell": True,
            })
            assert invite.status_code == 201, invite.text
            _, _, auth = enroll(cashiers, "employee", invite.json()["token"])
            assert cashiers.get("/api/owner/till", headers=auth).status_code in {401, 403}
            product = owner.post("/api/catalog", headers=csrf, json={
                "name": "Artículo SIMULADO", "unit": "pieza", "priceCents": 8000, "stockMilli": 12000,
            })
            assert product.status_code == 200, product.text
            auths.append(auth)
            csrf_tokens.append(csrf)
            products.append(product.json()["id"])

        paths = [f"/api/mobile/{fixture[0]}/till" for fixture in fixtures]
        pos = [f"/api/owner/pos/{fixture[0]}" for fixture in fixtures]
        opens = []
        for index in range(2):
            initial = {"openingFloatCents": 0 if index == 0 else 3500}
            key = str(uuid.uuid4())
            opened = write(cashiers, paths[index] + "/open", initial, auths[index], key)
            assert opened.status_code == 200, opened.text
            assert write(cashiers, paths[index] + "/open", initial, auths[index], key).json() == opened.json()
            assert write(cashiers, paths[index] + "/open", initial, auths[index]).status_code == 409
            opens.append(opened.json()["shift"]["id"])
        assert cashiers.get(paths[0], headers=auths[1]).status_code == 403
        main, other = [f"{path}/shifts/{shift}" for path, shift in zip(paths, opens)]
        assert write(cashiers, f"{paths[1]}/shifts/{opens[0]}/count", {"countedCents": 0}, auths[1]).status_code == 404

        # Hold a sale recorded in the open shift until after acceptance. Use
        # the first full second after the lease because handsets send seconds.
        lease = cashiers.post(pos[0] + "/offline-lease", headers=auths[0]).json()
        happened = lease["issuedAt"] + 1
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            tenant, store, user, _ = fixtures[0]
            conn.execute("""INSERT INTO sales (tenant_id,store_id,employee_id,status,payment_method,total_cents,charged_cents,paid_at)
                            VALUES (%s,%s,%s,'paid_pey','pey',1400,1400,now())""", (tenant, store, user))
        sale = {"items": [{"productId": products[0], "qtyMilli": 1000}],
                "cashReceivedCents": 10000, "expectedTotalCents": 8000}
        for _ in range(3):
            assert write(cashiers, pos[0] + "/sales", sale, auths[0]).json()["changeCents"] == 2000
        for direction, tender, amount in (("in", "cash", 1000), ("out", "cash", 1000), ("in", "transfer", 1200)):
            assert write(cashiers, main + "/movements", {
                "direction": direction, "tender": tender, "amountCents": amount, "reason": "Registrado SIMULADO",
            }, auths[0]).status_code == 200

        time.sleep(max(0, happened - time.time() + 0.01))
        count = {"countedCents": 22000}
        key = str(uuid.uuid4())
        frozen = write(cashiers, main + "/count", count, auths[0], key)
        assert frozen.status_code == 200, frozen.text
        assert frozen.json()["shift"]["status"] == "counted"
        assert not {"expectedCents", "varianceCents", "countedCents"}.intersection(frozen.json()["shift"])
        assert write(cashiers, main + "/count", count, auths[0], key).json() == frozen.json()
        assert write(cashiers, main + "/count", {"countedCents": 1}, auths[0], key).status_code == 409
        assert write(cashiers, paths[0] + "/open", {"openingFloatCents": 0}, auths[0]).status_code == 409
        assert owners[0].get("/api/owner/till").json()["items"] == []
        assert write(cashiers, main + "/deliver", {}, auths[0]).json()["shift"]["status"] == "delivered"

        owner_path = "/api/owner/till/shifts/" + opens[0]
        initial = owners[0].get("/api/owner/till").json()["items"][0]
        assert (initial["countedCents"], initial["expectedCents"], initial["varianceCents"]) == (22000, 24000, -2000)
        assert initial["openedBy"] == initial["countedBy"] == initial["deliveredBy"]
        assert initial["lateCount"] == 0
        review = {"decision": "accepted", "reason": "Se verificó el faltante", "lateCount": 0}
        assert write(owners[0], owner_path + "/review", review, {}).status_code == 403
        assert write(owners[1], owner_path + "/review", review, csrf_tokens[1]).status_code == 404
        assert write(owners[0], owner_path + "/review", {**review, "lateCount": 1}, csrf_tokens[0]).status_code == 409
        review_key = str(uuid.uuid4())
        review_result = write(owners[0], owner_path + "/review", review, csrf_tokens[0], review_key).json()
        assert review_result["status"] == "accepted"
        accepted = owners[0].get("/api/owner/till").json()["items"][0]
        assert write(cashiers, paths[0] + "/open", {"openingFloatCents": 500}, auths[0]).status_code == 200
        offline = {**sale, "leaseId": lease["leaseId"], "occurredAt": happened}
        key = str(uuid.uuid4())
        late = write(cashiers, pos[0] + "/offline-sales", offline, auths[0], key)
        assert late.status_code == 200, late.text
        assert write(cashiers, pos[0] + "/offline-sales", offline, auths[0], key).json() == late.json()
        assert owners[1].get(owner_path + "/movements?late=true").status_code == 404
        found = owners[0].get(owner_path + "/movements?late=true").json()["items"]
        assert [(row["saleId"], row["amountCents"]) for row in found] == [(late.json()["saleId"], 8000)]
        assert found[0]["recordedAt"] >= accepted["reviewedAt"]
        final = owners[0].get("/api/owner/till").json()["items"][0]
        assert final == {**accepted, "lateCount": 1, "lateCents": 8000}
        assert write(owners[0], owner_path + "/review", review, csrf_tokens[0], review_key).json() == review_result
        with pytest.raises(psycopg.errors.RaiseException), psycopg.connect(migrated_dsn) as conn:
            set_tenant_context(conn, tenant_id=fixtures[0][0], user_id=str(fixtures[0][2]))
            conn.execute("UPDATE till_shifts SET variance_cents=0 WHERE id=%s", (opens[0],))
        assert len(owners[0].get(owner_path + "/movements").json()["items"]) == 6

        assert write(cashiers, other + "/count", {"countedCents": 3500}, auths[1]).status_code == 200
        assert write(cashiers, other + "/deliver", {}, auths[1]).status_code == 200
        separate = owners[1].get("/api/owner/till").json()["items"]
        assert [(s["id"], s["varianceCents"], s["lateCount"]) for s in separate] == [(opens[1], 0, 0)]
        assert write(owners[1], f"/api/owner/till/shifts/{opens[1]}/review", {
            "decision": "observed", "reason": "Revisión de prueba", "lateCount": 0,
        }, csrf_tokens[1]).json()["status"] == "observed"


def test_management_lifecycle_keeps_pending_codi_and_prior_offline_sales(migrated_dsn, pg_cluster, tmp_path, monkeypatch):
    from contextlib import ExitStack
    from datetime import datetime
    import math
    import psycopg

    from server.identity import sha256_hex
    from server.pey import PeyClient
    from server.tests.conftest import sign_webhook

    secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    fixtures = []
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        for name in ("Lifecycle Norte SIMULADO", "Lifecycle Sur SIMULADO"):
            tenant, _, owner = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')",
                (str(uuid.uuid4()), name, uuid.uuid4().hex, name, name),
            ).fetchone()
            code = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                            VALUES (%s,%s,now()+interval '10 minutes')""", (sha256_hex(code), owner))
            product = conn.execute("""INSERT INTO products(tenant_id,name,unit,price_cents,stock_milli)
                VALUES (%s,'Artículo SIMULADO','pieza',8000,10000) RETURNING id""", (tenant,)).fetchone()[0]
            fixtures.append((str(tenant), str(owner), code, str(product), str(uuid.uuid4())))
        north = fixtures[0][0]
        (stalled_order,) = conn.execute("""INSERT INTO purchase_orders(tenant_id,status,created_at)
            VALUES (%s,'issued',now()-interval '10 days') RETURNING id""", (north,)).fetchone()
        (stalled_receipt,) = conn.execute("""INSERT INTO receipts(tenant_id,purchase_order_id,created_at)
            VALUES (%s,%s,now()-interval '8 days') RETURNING id""", (north, stalled_order)).fetchone()
        (open_ticket,) = conn.execute("""INSERT INTO support_tickets(tenant_id,created_at)
            VALUES (%s,now()-interval '2 days') RETURNING id""", (north,)).fetchone()

    key_counts = {}
    def provider(api_key):
        def receive(request):
            if request.method == "GET":
                return httpx.Response(503)
            key_counts[api_key] = key_counts.get(api_key, 0) + 1
            return httpx.Response(201, json={"id": f"QR-{api_key}", "qrImage": "YWJj"})
        return PeyClient(api_key, transport=httpx.MockTransport(receive))

    monkeypatch.setattr("server.runtime.PeyClient", provider)
    password = secrets.token_urlsafe(24)
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_EMAIL", "management@example.test")
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_PASSWORD", password)
    app = create_production_app(env={
        **_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private",
        "ABARPAY_PLATFORM_DB": str(tmp_path / "platform.db"),
        "ABARPAY_PG_CODI_CONFIGURATIONS": json.dumps([
            {"tenantId": tenant, "id": config, "apiKey": f"SIMULADO-{index}",
             "webhookSecret": secret if index == 0 else "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()}
            for index, (tenant, _, _, _, config) in enumerate(fixtures)
        ]),
    })

    def enroll(client, code):
        private, public = _make_device_key()
        device = str(uuid.uuid4())
        proof = sign_device(private, f"abarpay-owner-private:{device}:{sha256_hex(code)}")
        response = client.post("/api/auth/owner/private/redeem", json={
            "deviceId": device, "publicKey": public, "enrollmentCode": code, "signature": proof,
        })
        assert response.status_code == 200, response.text
        return private, device, {"Authorization": "Bearer " + response.json()["accessToken"]}

    def sign_browser(client, tenant, identity):
        private, device, headers = identity
        qr = parse_qr(client.post("/api/auth/challenge", json={"intent": "browser_login"}).json()["qr"])
        route = "/api/auth/challenge/" + qr["id"]
        payload = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant])
        approved = client.post(route + "/approve", headers=headers, json={
            "deviceId": device, "deviceSignature": sign_device(private, payload), "code": qr["code"], "tenantId": tenant,
        })
        assert approved.status_code == 200, approved.text
        session = client.post(route + "/exchange")
        assert session.status_code == 200, session.text
        return {"X-CSRF-Token": session.json()["csrfToken"]}

    def post(client, path, body, headers, key=None):
        return client.post(path, json=body, headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())})

    mgmt = "/api/platform/management/tenants"
    origin = {"Origin": "https://testserver"}
    with ExitStack() as stack:
        def client():
            return stack.enter_context(TestClient(app, base_url="https://testserver"))

        staff, phones, owner, other_owner = client(), client(), client(), client()
        assert staff.post("/api/platform/auth/login", json={
            "email": "management@example.test", "password": password,
        }).status_code == 200
        tenant, user, code, product, config = fixtures[0]
        other, _, other_code, other_product, other_config = fixtures[1]
        action = f"{mgmt}/{tenant}/lifecycle"
        suspend = {"expectedStatus": "active", "status": "suspended", "reason": "Suspensión QA"}
        assert post(staff, action, suspend, origin).status_code == 403
        assert staff.post("/api/platform/auth/password", json={
            "currentPassword": password, "newPassword": secrets.token_urlsafe(24),
        }).status_code == 200

        identity = enroll(phones, code)
        other_id = enroll(phones, other_code)
        owner_csrf = sign_browser(owner, tenant, identity)
        sign_browser(other_owner, other, other_id)
        auth, other_auth = identity[2], other_id[2]
        pos, other_pos = f"/api/owner/pos/{tenant}", f"/api/owner/pos/{other}"
        till = f"/api/mobile/{tenant}/till"
        assert post(phones, till + "/open", {"openingFloatCents": 0}, auth).status_code == 200
        lease = post(phones, pos + "/offline-lease", {}, auth).json()
        invite = post(owner, "/api/employee-enrollment/invitations", {"name": "Empleado SIMULADO"}, owner_csrf)
        assert invite.status_code == 201, invite.text
        charge_body = {"items": [{"productId": product, "qtyMilli": 1000}], "expectedTotalCents": 8000}
        cash = {**charge_body, "cashReceivedCents": 8000}
        offline = {**cash, "leaseId": lease["leaseId"], "occurredAt": lease["issuedAt"]}
        codi_key = str(uuid.uuid4())
        pending = post(phones, pos + "/codi", charge_body, auth, codi_key)
        assert pending.status_code == 200 and pending.json()["status"] == "pending", pending.text
        qr, folio = pending.json()["qrId"], pending.json()["saleId"]

        assert post(owner, action, suspend, owner_csrf).status_code == 401
        assert post(staff, action, suspend, {}).status_code == 403
        assert post(staff, action, {**suspend, "reason": " "}, origin).status_code == 422
        suspend_key = str(uuid.uuid4())
        suspended = post(staff, action, suspend, origin, suspend_key)
        assert suspended.status_code == 200 and suspended.json()["status"] == "suspended", suspended.text
        assert post(staff, action, suspend, origin, suspend_key).json() == suspended.json()
        assert post(staff, action, {**suspend, "reason": "Otro motivo"}, origin, suspend_key).status_code == 409
        assert post(staff, action, suspend, origin).status_code == 409

        assert owner.get("/api/tenant").json()["status"] == "suspended"
        assert owner.get("/api/catalog").status_code == 403
        assert post(owner, "/api/employee-enrollment/invitations", {"name": "Otro SIMULADO"}, owner_csrf).status_code == 403
        assert phones.post("/api/employee-enrollment/preview", json={"enrollmentCode": invite.json()["token"]}).status_code == 404
        assert post(phones, pos + "/offline-lease", {}, auth).status_code == 403
        assert post(phones, pos + "/sales", cash, auth).status_code == 403
        assert post(phones, pos + "/codi", charge_body, auth).status_code == 403
        assert post(phones, pos + "/codi", charge_body, auth, codi_key).json()["saleId"] == folio
        assert other_owner.get("/api/catalog").status_code == 200
        assert post(phones, other_pos + "/sales", {**cash, "items": [{"productId": other_product, "qtyMilli": 1000}]},
                    other_auth).status_code == 200

        cutoff = math.ceil(datetime.fromisoformat(suspended.json()["changedAt"]).timestamp())
        assert post(phones, pos + "/offline-sales", {**offline, "occurredAt": cutoff}, auth).status_code == 409
        assert post(phones, other_pos + "/offline-sales", offline, other_auth).status_code == 403
        late_key = str(uuid.uuid4())
        late = post(phones, pos + "/offline-sales", offline, auth, late_key)
        assert late.status_code == 200, late.text
        late_id = late.json()["saleId"]
        assert post(phones, pos + "/offline-sales", offline, auth, late_key).json()["saleId"] == late_id
        assert phones.get(pos + "/codi/" + folio, headers=auth).json()["status"] == "pending"

        alerts = staff.get(mgmt + f"/{tenant}/alerts").json()
        groups = {item["kind"]: item for item in alerts["alerts"]}
        assert groups["codi_review"]["items"][0]["id"] == folio
        assert groups["pey_failure"]["items"][0]["id"] == folio
        assert groups["late_offline_sale"]["items"][0]["id"] == late_id
        assert groups["pending_receipt"]["items"][0]["id"] == str(stalled_receipt)
        assert groups["stalled_purchase"]["items"][0]["id"] == str(stalled_order)
        assert groups["open_support"]["items"][0]["id"] == str(open_ticket)
        assert alerts["provider"]["lastSuccessAt"]
        assert alerts["connectivity"]["status"] == "unknown" and alerts["connectivity"]["lastObservedAt"]
        assert not any(item["count"] for item in staff.get(mgmt + f"/{other}/alerts").json()["alerts"])
        assert owner.get(mgmt + f"/{tenant}/alerts").status_code == 401

        payload, hook_headers = sign_webhook({
            "type": "codi.qr.payment_received", "codiQrId": qr, "transactionId": "qa-lifecycle-verified",
            "amount": 0.01,
        }, "qa-lifecycle-event", secret=secret)
        assert staff.post("/webhooks/pey/" + other_config, content=payload, headers=hook_headers).status_code == 401
        hook = "/webhooks/pey/" + config
        assert staff.post(hook, content=payload, headers=hook_headers).json()["outcome"] == "applied"
        assert staff.post(hook, content=payload, headers=hook_headers).json()["outcome"] == "duplicate"
        assert phones.get(pos + "/codi/" + folio, headers=auth).json()["status"] == "paid_pey"
        assert not any(group["count"] for group in staff.get(mgmt + f"/{tenant}/alerts").json()["alerts"]
                       if group["kind"] in {"codi_review", "pey_failure"})

        reactivated = {"expectedStatus": "suspended", "status": "active", "reason": "Reactivación QA"}
        assert post(staff, action, reactivated, origin).json()["status"] == "active"
        renewed = post(phones, pos + "/offline-lease", {}, auth).json()
        assert renewed["leaseId"] != lease["leaseId"]
        assert post(phones, pos + "/offline-sales", {**offline, "leaseId": renewed["leaseId"],
                    "occurredAt": renewed["issuedAt"]}, auth).status_code == 200
        assert post(phones, pos + "/sales", cash, auth).status_code == 200
        assert post(staff, action, {"expectedStatus": "active", "status": "closed", "reason": "Cierre QA"},
                    origin).json()["status"] == "closed"
        assert post(staff, action, {**reactivated, "expectedStatus": "closed"}, origin).status_code == 409
        assert owner.get("/api/catalog").status_code == 403
        assert owner.get("/api/owner/fiado/export").status_code == 200
        assert owner.get("/api/owner/closing-report?output=csv").status_code == 200
        archived = client()
        sign_browser(archived, tenant, identity)
        assert archived.get("/api/tenant").json()["status"] == "closed"
        assert archived.get("/api/owner/fiado/export").status_code == 200
        assert post(phones, pos + "/offline-sales", offline, auth, late_key).json()["saleId"] == late_id
        audit = staff.get(mgmt + f"/{tenant}/audit").json()["items"]
        assert [(row["previousStatus"], row["newStatus"], row["reason"]) for row in audit] == [
            ("active", "closed", "Cierre QA"), ("suspended", "active", "Reactivación QA"),
            ("active", "suspended", "Suspensión QA"),
        ]
        assert len({row["staffId"] for row in audit}) == 1
        assert other_owner.get("/api/tenant").json()["status"] == "active"
        assert key_counts == {"SIMULADO-0": 1}

    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        assert conn.execute("SELECT count(*) FROM payments WHERE sale_id=%s AND applied", (folio,)).fetchone() == (1,)
        assert conn.execute("SELECT lifecycle_late FROM sales WHERE id=%s", (late_id,)).fetchone() == (True,)
        assert conn.execute("SELECT count(*) FROM inventory_movements WHERE sale_id=%s", (late_id,)).fetchone() == (1,)
        assert conn.execute("SELECT count(*),sum(amount_cents) FROM till_movements WHERE sale_id=%s",
                            (late_id,)).fetchone() == (1, 8000)
        assert conn.execute("SELECT count(*) FROM till_movements WHERE sale_id=%s", (folio,)).fetchone() == (0,)


def test_employee_task_completion_and_team_status_stay_within_two_businesses(migrated_dsn, pg_cluster, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from datetime import timedelta

    import psycopg

    from server.identity import sha256_hex

    fixtures = []
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        day = conn.execute("SELECT (now() AT TIME ZONE 'Pacific/Honolulu')::date").fetchone()[0]
        for name in ("Tareas Norte SIMULADO", "Tareas Sur SIMULADO"):
            tenant, _, owner = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'Pacific/Honolulu')",
                (str(uuid.uuid4()), name, uuid.uuid4().hex, name, name),
            ).fetchone()
            code = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                            VALUES (%s,%s,now()+interval '10 minutes')""", (sha256_hex(code), owner))
            fixtures.append((str(tenant), code))
        conn.execute("INSERT INTO day_tasks(tenant_id,key,title) VALUES (%s,'legacy-task','Tarea anterior')",
                     (fixtures[0][0],))

    app = create_production_app(env={**_prod_env(migrated_dsn), "ABARPAY_OWNER_SMS_PROVIDER": "private",
                                     "ABARPAY_PLATFORM_DB": str(tmp_path / "platform.db")})
    invites = "/api/employee-enrollment/invitations"
    devices_path = invites + "?include_devices=true"
    tasks = "/api/owner/tasks"

    def enroll(client, role, code):
        key, public = _make_device_key()
        device = str(uuid.uuid4())
        endpoint = "/api/auth/owner/private/redeem" if role == "owner" else "/api/employee-enrollment/redeem"
        response = client.post(endpoint, json={
            "deviceId": device, "publicKey": public, "enrollmentCode": code,
            "signature": sign_device(key, f"abarpay-{role}-private:{device}:{sha256_hex(code)}"),
        })
        assert response.status_code == 200, response.text
        return key, device, {"Authorization": "Bearer " + response.json()["accessToken"]}

    def browser_sign_in(client, tenant, code):
        key, device, auth = enroll(client, "owner", code)
        qr = parse_qr(client.post("/api/auth/challenge", json={"intent": "browser_login"}).json()["qr"])
        path = "/api/auth/challenge/" + qr["id"]
        message = NL.join([qr["id"], qr["nonce"], str(qr["exp"]), qr["intent"], tenant])
        approved = client.post(path + "/approve", headers=auth, json={
            "deviceId": device, "deviceSignature": sign_device(key, message), "code": qr["code"], "tenantId": tenant,
        })
        assert approved.status_code == 200, approved.text
        return {"X-CSRF-Token": client.post(path + "/exchange").json()["csrfToken"]}

    with ExitStack() as stack:
        def client():
            return stack.enter_context(TestClient(app, base_url="https://testserver"))

        a, b, phone = client(), client(), client()
        (north, north_code), (south, south_code) = fixtures
        north_authority = browser_sign_in(a, north, north_code)
        south_authority = browser_sign_in(b, south, south_code)
        assert phone.get(devices_path).status_code == 401

        invite_a = a.post(invites, headers=north_authority, json={"name": "Nora"}).json()
        invite_b = b.post(invites, headers=south_authority, json={"name": "Sofía"}).json()
        north_before = a.get(devices_path).json()
        assert north_before["devices"] == []
        assert [(i["id"], i["status"], i["replacement"]) for i in north_before["items"]] == [
            (invite_a["id"], "pending", False),
        ]

        _, _, auth_a = enroll(phone, "employee", invite_a["token"])
        _, _, auth_b = enroll(phone, "employee", invite_b["token"])
        nuser = phone.get("/api/me/memberships", headers=auth_a).json()["actorId"]
        suser = phone.get("/api/me/memberships", headers=auth_b).json()["actorId"]
        linked_a = a.get(devices_path).json()
        assert linked_a["items"][0]["status"] == "accepted" and linked_a["items"][0]["acceptedAt"]
        assert "token" not in linked_a["items"][0]
        assert linked_a["devices"] == [{"userId": nuser, "status": "linked",
            "linkedAt": linked_a["devices"][0]["linkedAt"], "canReplace": True, "replacementExpiresAt": None}]
        assert linked_a["devices"][0]["linkedAt"]
        assert [row["userId"] for row in b.get(devices_path).json()["devices"]] == [suser]

        def create(owner, csrf, title, person, due, active=True, expected=200):
            response = owner.post(tasks, headers={**csrf, "Idempotency-Key": str(uuid.uuid4())},
                                  json={"title": title, "employeeId": person, "dueDate": due, "active": active})
            assert response.status_code == expected, response.text
            return response.json()

        yesterday = (day - timedelta(days=1)).isoformat()
        due_task = create(a, north_authority, "Revisar compras", nuser, yesterday)
        today_task = create(a, north_authority, "Limpiar aparador", nuser, day.isoformat())
        archived = create(a, north_authority, "Tarea archivada", nuser, yesterday, active=False)
        south_task = create(b, south_authority, "Contar cajas", suser, yesterday)
        create(a, north_authority, "Ajena", suser, yesterday, expected=422)
        assert (due_task["status"], today_task["status"], archived["status"]) == ("overdue", "open", "archived")
        legacy = a.get(tasks + "?view=open").json()
        assert legacy["counts"] == {"overdue": 1, "open": 2, "completed": 0, "archived": 1}
        assert [row["dueDate"] for row in legacy["items"]] == [day.isoformat(), None]
        first_page = a.get(tasks + "?view=open&limit=1").json()
        assert first_page["hasMore"] and first_page["counts"] == legacy["counts"]
        assert first_page["items"][0]["id"] == today_task["id"]

        staff_tasks = f"/api/employee/{north}/tasks"
        completion = staff_tasks + "/" + due_task["id"] + "/complete"
        assert [r["id"] for r in phone.get(staff_tasks, headers=auth_a).json()["items"]] == [
            due_task["id"], today_task["id"],
        ]
        assert phone.post(completion, headers=auth_b).status_code == 403
        assert phone.post(staff_tasks + "/" + south_task["id"] + "/complete", headers=auth_a).status_code == 404
        assert phone.post(staff_tasks + "/" + archived["id"] + "/complete", headers=auth_a).status_code == 404
        assert phone.get(tasks, headers=auth_a).status_code in (401, 403)

        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(lambda _: phone.post(completion, headers=auth_a), range(2)))
        assert [res.status_code for res in responses] == [200, 200]
        completed = responses[0].json()
        assert responses[1].json() == completed
        assert completed["completedAt"] and completed["completedBy"] == nuser
        assert [r["id"] for r in phone.get(staff_tasks, headers=auth_a).json()["items"]] == [today_task["id"]]
        recent = phone.get(staff_tasks, params={"include_completed": True}, headers=auth_a).json()["items"]
        assert [r["id"] for r in recent] == [today_task["id"], due_task["id"]]
        summary = a.get(tasks + "?view=completed").json()
        assert summary["items"][0]["completedByName"] == "Nora"
        assert summary["counts"] == {"overdue": 0, "open": 2, "completed": 1, "archived": 1}
        assert b.get(tasks + "?view=completed").json()["items"] == []
        assert a.patch(tasks + "/" + due_task["id"], headers=north_authority, json={
            "title": "Otro título", "employeeId": nuser, "dueDate": yesterday,
        }).status_code == 409
        assert a.patch(tasks + "/" + today_task["id"], headers=north_authority, json={
            "title": today_task["title"], "employeeId": nuser,
        }).json()["dueDate"] == day.isoformat()

        replacement_path = invites + "/replacement/" + nuser
        assert b.post(replacement_path, headers=south_authority).status_code == 404
        replacement = a.post(replacement_path, headers=north_authority).json()
        switching = a.get(devices_path).json()
        assert switching["items"][0]["replacement"] and switching["items"][0]["status"] == "pending"
        assert switching["devices"][0]["replacementExpiresAt"]
        assert switching["devices"][0]["linkedAt"] == linked_a["devices"][0]["linkedAt"]
        _, _, new_auth = enroll(phone, "employee", replacement["token"])
        after = a.get(devices_path).json()
        assert after["items"][0]["status"] == "accepted"
        assert after["devices"][0]["replacementExpiresAt"] is None
        assert after["devices"][0]["linkedAt"] != linked_a["devices"][0]["linkedAt"]
        assert phone.get(staff_tasks, headers=auth_a).status_code == 401
        assert phone.post(completion, headers=new_auth).json() == completed

        colleague = a.post(invites, headers=north_authority, json={"name": "Otro empleado"}).json()
        _, _, colleague_auth = enroll(phone, "employee", colleague["token"])
        assert phone.get(staff_tasks, headers=colleague_auth).json()["items"] == []
        assert phone.post(staff_tasks + "/" + today_task["id"] + "/complete",
                          headers=colleague_auth).status_code == 404

        expired_invite = b.post(invites, headers=south_authority, json={"name": "Invitación vencida"}).json()
        revoked_invite = b.post(invites, headers=south_authority, json={"name": "Invitación revocada"}).json()
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            conn.execute("UPDATE owner_auth.employee_enrollments SET expires_at=now() WHERE id=%s",
                         (expired_invite["id"],))
        assert b.delete(invites + "/" + revoked_invite["id"], headers=south_authority).status_code == 200
        assert {i["id"]: i["status"] for i in b.get(devices_path).json()["items"]} == {
            expired_invite["id"]: "expired", revoked_invite["id"]: "revoked", invite_b["id"]: "accepted",
        }

        disabled = a.patch("/api/tenant/members/" + nuser, headers=north_authority, json={"active": False})
        assert disabled.status_code == 200, disabled.text
        assert phone.post(staff_tasks + "/" + today_task["id"] + "/complete", headers=new_auth).status_code in (401, 403)
        assert {d["userId"]: d["canReplace"] for d in a.get(devices_path).json()["devices"]}[nuser] is False


def test_support_workflow_and_shared_pey_review_two_tenants(migrated_dsn, pg_cluster, monkeypatch, tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import psycopg

    from server.identity import sha256_hex
    from server.pey import PeyClient
    from server.platform_auth import COOKIE_NAME
    from server.tests.conftest import TEST_SECRET, sign_webhook

    tenants = []
    with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
        for name in ("Soporte Norte SIMULADO", "Soporte Sur SIMULADO"):
            tenant, _, user = conn.execute(
                "SELECT * FROM signup_tenant('phone',%s,'',%s,%s,%s,%s,'America/Mexico_City')",
                (str(uuid.uuid4()), name, uuid.uuid4().hex, name, name),
            ).fetchone()
            code = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO owner_auth.private_enrollments(code_hash,user_id,expires_at)
                            VALUES (%s,%s,now()+interval '10 minutes')""", (sha256_hex(code),user))
            product = conn.execute("""INSERT INTO products(tenant_id,name,unit,price_cents,stock_milli)
                VALUES (%s,'QA','pieza',800,5000) RETURNING id""",(tenant,)).fetchone()[0]
            tenants.append((str(tenant),code,str(product)))
    north, south = (row[0] for row in tenants)
    config, rotated = uuid.uuid4(), uuid.uuid4()
    entered, release = threading.Event(), threading.Event()
    mode = ["empty"]
    calls = []

    def provider(key):
        def handler(request):
            calls.append((key,request.method))
            if request.method == "POST":
                return httpx.Response(200,json={"id":"QR-MANUAL-SIMULADO","qrImage":"YWJj"})
            if mode[0] == "timeout":
                raise httpx.ReadTimeout("SIMULADO", request=request)
            if mode[0] == "race":
                entered.set()
                assert release.wait(timeout=8)
            if mode[0] == "mismatch":
                items = [{"transactionId":"qa-mismatch","amount":0.02,"status":"paid"}]
            elif mode[0] == "race":
                items = [{"transactionId":"qa-review-verified","amount":0.01,"status":"paid"}]
            else:
                items = []
            return httpx.Response(200,json={"items":items})
        return PeyClient(key,transport=httpx.MockTransport(handler))

    monkeypatch.setattr("server.runtime.PeyClient",provider)
    pwd = secrets.token_urlsafe(28)
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_EMAIL","support@example.test")
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_PASSWORD",pwd)
    app = create_production_app(env={**_prod_env(migrated_dsn),"ABARPAY_OWNER_SMS_PROVIDER":"private",
        "ABARPAY_PLATFORM_DB":str(tmp_path/"staff.db"),
        "ABARPAY_PG_CODI_CONFIGURATIONS":json.dumps([
            {"tenantId":north,"id":str(config),"apiKey":"SIMULADO-original","webhookSecret":TEST_SECRET},
        ])})

    def enroll(phone, code, role="owner"):
        key, public = _make_device_key()
        device = str(uuid.uuid4())
        route = "/api/auth/owner/private/redeem" if role=="owner" else "/api/employee-enrollment/redeem"
        response = phone.post(route,json={"deviceId":device,"publicKey":public,"enrollmentCode":code,
            "signature":sign_device(key,f"abarpay-{role}-private:{device}:{sha256_hex(code)}")})
        assert response.status_code == 200,response.text
        return key,device,{"Authorization":"Bearer "+response.json()["accessToken"]}

    def browser(client, phone, tenant, code):
        key,device,auth = enroll(phone,code)
        qr = parse_qr(client.post("/api/auth/challenge",json={"intent":"browser_login"}).json()["qr"])
        route = "/api/auth/challenge/"+qr["id"]
        signature = sign_device(key,NL.join([qr["id"],qr["nonce"],str(qr["exp"]),qr["intent"],tenant]))
        assert client.post(route+"/approve",headers=auth,json={"deviceId":device,"deviceSignature":signature,
                           "code":qr["code"],"tenantId":tenant}).status_code==200
        return auth,{"X-CSRF-Token":client.post(route+"/exchange").json()["csrfToken"]}

    def post(client, path, data, auth=None, *, key=None, expected=200):
        response = client.post(path,json=data,headers={**(auth or {}),"Idempotency-Key":key or str(uuid.uuid4())})
        assert response.status_code == expected,response.text
        return response.json()

    with ExitStack() as stack:
        def client():
            return stack.enter_context(TestClient(app,base_url="https://testserver"))

        a,b,phone,admin,ops,marketing = [client() for _ in range(6)]
        assert admin.post("/api/platform/auth/login",json={"email":"support@example.test","password":pwd}).status_code==200
        queue = "/api/platform/support/queue"
        assert admin.get(queue).status_code==403
        assert admin.post("/api/platform/auth/password",json={"currentPassword":pwd,
                          "newPassword":secrets.token_urlsafe(26)}).status_code==200
        store=app.state.platform_auth
        staff=store.session_staff(admin.cookies.get(COOKIE_NAME))
        for session,role in ((ops,"operations"),(marketing,"marketing")):
            token,_=store.invite(email=role+"@example.test",name=role,role=role,actor=staff)
            person=store.accept_invite(token,name=role,password=secrets.token_urlsafe(26))
            session.cookies.set(COOKIE_NAME,store.create_session(person.id))
            if role=="operations":
                operations_id=person.id
        assert marketing.get(queue).status_code==403
        assert a.get(queue).status_code==401
        owner_auth, ac = browser(a,phone,north,tenants[0][1])
        _, bc = browser(b,phone,south,tenants[1][1])
        employee_invite=post(a,"/api/employee-enrollment/invitations",{"name":"QA"},ac,expected=201)
        _,_,employee_auth=enroll(phone,employee_invite["token"],"employee")
        root="/api/owner/support/tickets"
        assert phone.get(root,headers=employee_auth).status_code in (401,403)
        assert a.post(root,json={"subject":"Acceso","category":"access","note":"QA"},
                      headers={"Idempotency-Key":str(uuid.uuid4())}).status_code==403
        mobile=f"/api/owner/pos/{north}/codi"
        sale=post(phone,mobile,{"expectedTotalCents":800,"items":[{"productId":tenants[0][2],"qtyMilli":1000}]},owner_auth)
        folio=sale["saleId"]
        trace=f"/api/owner/support/sales/{folio}"
        credentials=app.state.codi_configurations[config]
        app.state.codi_active[uuid.UUID(north)] = type(credentials)(
            uuid.UUID(north),rotated,provider("SIMULADO-actual"),TEST_SECRET)
        note={"subject":"Pago pendiente","category":"payment","note":"Detalle comprador SIMULADO","saleId":folio}
        ticket=post(a,root,note,ac)["id"]
        post(b,root,note,bc,expected=404)
        second=post(b,root,{"subject":"Acceso","category":"access","note":"Sin folio"},bc)["id"]
        assert a.get(root+"/"+second).status_code==404
        operations=f"/api/platform/support/tenants/{north}/tickets/{ticket}"
        origin={"Origin":"https://testserver"}
        assert not ops.get(queue).json()["items"][0].keys() & {"note","saleId","subject"}
        assert ops.post(operations+"/access",json={"reason":"QA"}).status_code==403
        post(ops,operations.replace(north,south)+"/access",{"reason":"QA"},origin,expected=404)
        assert post(ops,operations+"/access",{"reason":"Investigar pago"},origin)["saleId"]==folio

        def change(session, path, action, version, **extra):
            return post(session,path+"/actions",{"action":action,"version":version,
                         **{k:v for k,v in extra.items() if k not in {"headers","key","expected"}}},
                         extra.get("headers"),key=extra.get("key"),expected=extra.get("expected",200))

        key=str(uuid.uuid4())
        assigned=change(ops,operations,"assignment",0,assigneeId=operations_id,headers=origin,key=key)
        assert change(ops,operations,"assignment",0,assigneeId=operations_id,headers=origin,key=key)==assigned
        change(ops,operations,"assignment",0,assigneeId=None,headers=origin,key=key,expected=409)
        change(ops,operations,"severity",1,severity="urgent",message="QA prioridad",headers=origin)
        change(ops,operations,"note",2,message="Nota interna QA",headers=origin)
        change(ops,operations,"reply",3,message="Respuesta visible QA",headers=origin)
        owner_detail=a.get(root+"/"+ticket).json()
        assert owner_detail["queueStatus"]=="assigned" and "assigneeId" not in owner_detail
        assert [(x["kind"],x["message"]) for x in owner_detail["events"]]==[("reply","Respuesta visible QA")]
        assert ops.get(queue,params={"status":"assigned","severity":"urgent","tenant":north}).json()["items"][0]["id"]==ticket
        change(a,root+"/"+ticket,"resolve",4,message="Cierre del dueño",headers=ac)
        change(ops,operations,"reopen",5,message="Seguimiento",headers=origin)
        change(ops,operations,"resolve",6,message="Cierre de Operaciones",headers=origin)
        change(a,root+"/"+ticket,"reopen",7,message="Sigue pendiente",headers=ac)
        with ThreadPoolExecutor(max_workers=2) as workers:
            writes=list(workers.map(lambda label: a.post(root+"/"+ticket+"/actions",
                json={"action":"reply","message":label,"version":8},
                headers={**ac,"Idempotency-Key":str(uuid.uuid4())}), ("uno","dos")))
        assert sorted(x.status_code for x in writes)==[200,409]
        history=post(ops,operations+"/access",{"reason":"Auditar historial"},origin)
        assert history["assigneeId"]==operations_id and history["status"]=="open"
        assert {x["message"] for x in history["events"] if x["kind"]=="resolve"}=={"Cierre del dueño","Cierre de Operaciones"}
        assert any(x["kind"]=="access" and x["message"]=="Investigar pago" for x in history["events"])

        assert post(a,trace+"/review",{},ac)["outcome"]=="recently_checked"
        assert calls==[("SIMULADO-original","POST")]
        assert post(ops,operations+"/review",{"reason":"Verificar referencia"},origin)["outcome"]=="no_payment"
        assert post(ops,operations+"/review",{"reason":"Reintento prematuro"},origin)["outcome"]=="recently_checked"
        assert a.get(trace).json()["review"]["lastSuccessfulCheckAt"]
        success=a.get(trace).json()["review"]["lastSuccessfulCheckAt"]

        def age():
            with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
                conn.execute("""UPDATE sales SET pey_qr_available_at=now()-interval '2 minutes',
                    pey_manual_at=now()-interval '31 seconds',pey_last_checked_at=now()-interval '5 seconds'
                    WHERE id=%s""",(folio,))

        age()
        mode[0]="timeout"
        assert post(a,trace+"/review",{},ac)["outcome"]=="provider_unavailable"
        assert a.get(trace).json()["review"]["lastSuccessfulCheckAt"]==success
        assert phone.get(mobile+"/"+folio,headers=owner_auth).json()["status"]=="pending"
        age()
        app.state.codi_configurations.pop(config)
        assert post(a,trace+"/review",{},ac)["outcome"]=="provider_unavailable"
        app.state.codi_configurations[config]=credentials
        age()
        mode[0]="mismatch"
        assert post(ops,operations+"/review",{"reason":"Diferencia"},origin)["outcome"]=="discrepancy"
        age()
        mode[0]="race"
        with ThreadPoolExecutor(max_workers=1) as worker:
            review=worker.submit(post,a,trace+"/review",{},ac)
            try:
                assert entered.wait(timeout=6)
                assert post(ops,operations+"/review",{"reason":"Concurrencia"},origin)["outcome"]=="recently_checked"
                payload,signed=sign_webhook({"type":"codi.qr.payment_received","codiQrId":sale["qrId"],
                    "transactionId":"qa-review-verified","amount":0.01},"qa-support-webhook")
                response=ops.post("/webhooks/pey/"+str(config),content=payload,headers=signed)
                assert response.json()["outcome"]=="applied",response.text
            finally:
                release.set()
            assert review.result(timeout=6)["outcome"]=="confirmed"
        assert phone.get(mobile+"/"+folio,headers=owner_auth).json()["status"]=="paid_pey"
        assert a.get(root+"/"+ticket).json()["status"]=="open"
        assert b.get(trace).status_code==404
        assert all(key=="SIMULADO-original" for key,_ in calls)
        with psycopg.connect(pg_cluster["superuser_dsn"]) as conn:
            assert conn.execute("SELECT count(*) FROM payments WHERE sale_id=%s AND applied",(folio,)).fetchone()==(1,)
            assert conn.execute("SELECT count(*) FROM inventory_movements WHERE sale_id=%s",(folio,)).fetchone()==(1,)
            assert conn.execute("SELECT count(*) FROM pey_review_events WHERE sale_id=%s AND outcome='confirmed'",(folio,)).fetchone()==(1,)
