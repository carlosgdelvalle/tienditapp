"""Production runtime factory for Abarpay (PostgreSQL + verified identity).

This module is the production entry point for the tenancy/identity vertical
slice. It is intentionally separate from server/main.py, which remains the
deployed SQLite demo factory.

Normal isolated production entry command (not deployed yet; render.yaml still
points at the demo):

    uvicorn server.runtime:create_production_app --factory --host 0.0.0.0 --port PORT

Migrations are a separate setup/release step (the migrator principal), not a
runtime concern: apply migrations/001_schema.sql through 027_support_and_pey.sql,
in numeric order, before starting the app (CI does this with psql). The app
itself verifies the migrated schema and service role and then fails closed.

This is a vertical slice, not feature parity with the SQLite demo. It currently
exposes identity/team, signup, catalog, cash, inventory/fiado/expenses, the
owner console and the separate staff platform console. CoDi is opt-in
per demo store, using its PEY API key’s linked bank account.
"""

from __future__ import annotations

import html
import json
import logging
import os
from pathlib import Path
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, Iterator, Mapping
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from .auth import AuthConfig, TokenValidator, ValidatedToken
from .business_pg import register as register_business_routes
from .till_pg import router as till_router
from .auth_routes import (
    IdentityContext,
    register as register_auth_routes,
    require_identity,
)
from .codi_pg import CodiConfiguration, router as codi_router
from .config import Settings
from .pey import PeyClient
from .private_employee_pg import enrollment_page, router as private_employee_router
from .db_pg import SERVICE_ROLE, create_pool
from .employee_operations_pg import mobile_fiado_router, router as employee_operations_router
from .identity_pg import PostgresIdentityStore
from .margin_report_pg import router as margin_report_router
from .mobile_inventory_pg import router as mobile_inventory_router
from .mobile_receiving_pg import console_router as browser_receiving_router, router as mobile_receiving_router
from .owner_phone import PhoneAuth, PhoneSettings, register_phone
from .owner_operations_pg import router as owner_operations_router
from .routes_landing import landing_page_response, register as register_landing_routes
from .routes_platform import register as register_platform_routes
from .support_pg import router as owner_support_router
from .onboarding import (
    DEFAULT_TIMEZONE,
    OnboardingError,
    OnboardingService,
    PostgresOnboardingStore,
)

logger = logging.getLogger("abarpay.production")

_TRUE_VALUES = {"1", "true", "yes", "si", "sí", "on"}
SERVER_ROOT = Path(__file__).resolve().parent

_TENANT_ISOLATION_TABLES = (
    "stores", "products", "sales", "sale_items", "payments",
    "inventory_movements", "fiado_customers", "fiado_entries",
    "fiado_drafts", "expenses", "day_tasks", "bank_accounts",
    "purchase_orders", "receipts", "till_shifts", "outbox_devices",
    "outbox_applied", "cash_offline_leases", "webhook_events", "barcodes", "store_settings",
    "support_tickets", "till_movements", "till_intents",
)


def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in _TRUE_VALUES


@dataclass(frozen=True)
class ProductionRuntime:
    service_dsn: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ProductionRuntime":
        env = os.environ if env is None else env
        if (env.get("ABARPAY_RUNTIME") or "").strip().lower() != "production":
            raise RuntimeError("production runtime requires ABARPAY_RUNTIME=production")
        if _env_bool(env, "MODO_DEMO", True):
            raise RuntimeError("production runtime requires MODO_DEMO=false")
        service_dsn = (env.get("ABARPAY_PG_DSN") or "").strip()
        if not service_dsn:
            raise RuntimeError("production runtime requires ABARPAY_PG_DSN")
        return cls(service_dsn=service_dsn)


def _verify_invariants(conn: Any, extra_tables: tuple[str, ...] = ()) -> None:
    """Fail closed when the login principal or migrated schema is unsafe.

    Runs on a fresh service connection (autocommit). It checks the login
    principal (session_user) is non-superuser and non-BYPASSRLS, that the
    NOLOGIN service role abarpay_app exists and can be assumed with SET ROLE,
    that the service role owns no tables, and that every business table has
    RLS + FORCE + a tenant_isolation policy.
    """

    with conn.cursor() as cur:
        cur.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles "
            "WHERE rolname = session_user"
        )
        login = cur.fetchone()
        if login is None or login != (False, False):
            raise RuntimeError(
                "login principal must be non-superuser and non-BYPASSRLS"
            )

        cur.execute(
            "SELECT rolsuper, rolbypassrls, rolcanlogin "
            "FROM pg_roles WHERE rolname = %s",
            (SERVICE_ROLE,),
        )
        row = cur.fetchone()
        if row is None:
            raise RuntimeError("service role is missing; apply the migrations first")
        if row != (False, False, False):
            raise RuntimeError("service role violates privileges: " + repr(row))

        cur.execute(
            """SELECT EXISTS (
                   SELECT FROM pg_policy p CROSS JOIN LATERAL unnest(p.polroles) AS role_id
                   WHERE p.polname = 'schema_owner_access' AND role_id <> 0
                     AND pg_has_role(session_user, role_id, 'MEMBER')
               )"""
        )
        if cur.fetchone()[0]:
            raise RuntimeError("service login must be separate from the schema owner")

        cur.execute("SET ROLE " + SERVICE_ROLE)
        cur.execute("SELECT current_user")
        if cur.fetchone()[0] != SERVICE_ROLE:
            raise RuntimeError("login principal cannot assume the service role")

        cur.execute(
            "SELECT count(*) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_roles r ON r.oid = c.relowner "
            "WHERE n.nspname = %s AND r.rolname = %s",
            ("public", SERVICE_ROLE),
        )
        if cur.fetchone()[0] != 0:
            raise RuntimeError("service role owns tables; it must not")

        cur.execute(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind = %s",
            ("public", "r"),
        )
        flags = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        cur.execute(
            "SELECT tablename, policyname FROM pg_policies "
            "WHERE schemaname = %s",
            ("public",),
        )
        policies: dict = {}
        for table, policy in cur.fetchall():
            policies.setdefault(table, set()).add(policy)

    for table in _TENANT_ISOLATION_TABLES + extra_tables:
        rls, forced = flags.get(table, (False, False))
        if not rls or not forced:
            raise RuntimeError(table + " lacks RLS/FORCE row security")
        if not any("tenant_isolation" in p for p in policies.get(table, set())):
            raise RuntimeError(table + " lacks a tenant_isolation policy")


class ProductionSignupIn(BaseModel):
    name: str
    storeName: str
    timezone: str | None = None


def _onboarding_service(request: Request) -> OnboardingService:
    return request.app.state.onboarding_service


signup_router = APIRouter(prefix="/api")
health_router = APIRouter(prefix="/api")
console_router = APIRouter()
invite_router = APIRouter()


@console_router.get("/console", include_in_schema=False)
def owner_console():
    page = SERVER_ROOT / "static" / "owner-console.html"
    if not page.exists():
        return JSONResponse(status_code=404, content={"detail": "Consola no disponible"})
    return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@console_router.get("/console/operations.js", include_in_schema=False)
def owner_console_operations():
    return FileResponse(
        SERVER_ROOT / "static" / "owner-operations.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@console_router.get("/console/modules.js", include_in_schema=False)
def owner_console_modules():
    return FileResponse(SERVER_ROOT / "static" / "owner-modules.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@invite_router.get("/invite/{token}", include_in_schema=False)
def invite_page(token: str):
    """Serve the employee invitation CTA that deep-links into the app."""

    safe_token = html.escape(token)
    deep_link = "abarpay://equipo/" + safe_token
    page = "".join(
        [
            "<!doctype html>",
            '<html lang="es">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Abarpay · Invitación de empleado</title>",
            "</head>",
            "<body>",
            "<h1>Abarpay</h1>",
            "<p>Te invitaron a unirte al equipo de la tienda.</p>",
            f'<p><a href="{html.escape(deep_link, quote=True)}">Abrir Abarpay</a></p>',
            "<p>Si la app no se abre sola, toca el botón.</p>",
            "<script>window.location.href = "
            + json.dumps(deep_link)
            + ";</script>",
            "</body>",
            "</html>",
        ]
    )
    return HTMLResponse(content=page, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
    })


@signup_router.post("/signup")
def signup(
    body: ProductionSignupIn,
    request: Request,
    ctx: IdentityContext = Depends(require_identity),
    service: OnboardingService = Depends(_onboarding_service),
) -> dict[str, Any]:
    """Atomic signup: tenant + store + owner membership from verified identity.

    The account comes from verified credentials. Staff identities cannot
    create merchant tenants.
    """

    if request.app.state.private_owner_enrollment or ctx.user.idp not in {"phone", "auth0"}:
        raise HTTPException(
            status_code=403,
            detail="Esta cuenta no puede registrar tiendas.",
        )
    try:
        result = service.signup(
            email=(ctx.token.email or "") if isinstance(ctx.token, ValidatedToken) else "",
            owner_name=body.name,
            store_name=body.storeName,
            idp=ctx.user.idp,
            external_sub=ctx.user.external_sub,
            timezone=body.timezone or DEFAULT_TIMEZONE,
        )
    except OnboardingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    user = service.get_user(result.user_id)
    tenant = service.get_tenant(result.tenant_id)
    store = service.get_store(result.tenant_id)
    return {
        "user": {
            "id": result.user_id,
            "email": user.email if user else "",
            "name": user.name if user else "",
        },
        "tenant": {
            "id": result.tenant_id,
            "slug": tenant.slug if tenant else "",
            "name": tenant.name if tenant else "",
            "timezone": tenant.timezone if tenant else DEFAULT_TIMEZONE,
        },
        "store": {
            "id": result.store_id,
            "name": store.name if store else "",
        },
        "membership": {
            "role": "owner",
            "canSell": True,
            "canFiado": True,
            "canInventory": True,
            "active": True,
        },
    }


@health_router.get("/health")
def health(request: Request) -> JSONResponse:
    pool = request.app.state.pool
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1")
        pg = "ok"
    except Exception:  # pragma: no cover
        pg = "error"
    payload = {
        "status": "ok" if pg == "ok" else "degraded",
        "runtime": "production",
        "pg": pg,
        "codiDemoConfigured": bool(request.app.state.codi_active),
    }
    return JSONResponse(status_code=200 if pg == "ok" else 503, content=payload)


def _onboarding_error_handler(request: Request, exc: OnboardingError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


def _verified_account_label(last_four: str | None) -> str | None:
    if last_four is None or last_four == "":
        return None
    if not isinstance(last_four, str) or len(last_four) != 4 or not last_four.isascii() or not last_four.isdigit():
        raise ValueError("Expected four digits for the verified account")
    return f"Cuenta •••• {last_four}"


def create_production_app(
    settings: Settings | None = None,
    *,
    env: Mapping[str, str] | None = None,
    auth_config: AuthConfig | None = None,
    validator: TokenValidator | None = None,
    phone_settings: PhoneSettings | None = None,
    pey_client: PeyClient | None = None,
) -> FastAPI:
    """Build the production app. Raises (fails closed) if preconditions fail."""

    runtime = ProductionRuntime.from_env(env)
    environ = os.environ if env is None else env
    tenant_value = environ.get("ABARPAY_PG_CODI_TENANT_ID", "").strip()
    codi_tenant = UUID(tenant_value) if tenant_value else None
    codi_key = environ.get("ABARPAY_PG_PEY_API_KEY", "").strip()
    codi_secret = (environ.get("ABARPAY_PG_PEY_WEBHOOK_SECRET", "").strip()
                   or environ.get("PEY_WEBHOOK_SECRET", "").strip())
    if codi_tenant and (not codi_secret or not (pey_client or codi_key)):
        raise RuntimeError("PostgreSQL CoDi requires a PEY API key and webhook secret")
    try:
        additional_codi = json.loads(environ.get("ABARPAY_PG_CODI_CONFIGURATIONS", "[]"))
        if not isinstance(additional_codi, list):
            raise ValueError
        parsed_codi = [
            (UUID(row["tenantId"]), UUID(row["id"]), row["apiKey"].strip(),
             row["webhookSecret"].strip(), row.get("active", True),
             _verified_account_label(row.get("verifiedAccountLast4")))
            for row in additional_codi
        ]
        legacy_account_label = _verified_account_label(environ.get("ABARPAY_PG_CODI_VERIFIED_ACCOUNT_LAST4"))
        configured_keys = [(row[0], row[2], row[3]) for row in parsed_codi]
        if codi_tenant:
            configured_keys.append((codi_tenant, codi_key, codi_secret))
        if (len({row[1] for row in parsed_codi}) != len(parsed_codi)
                or len({row[2] for row in configured_keys}) != len(configured_keys)
                or len({(row[0], row[1]) for row in configured_keys}) != len({row[1] for row in configured_keys})
                or any(not row[2] or not row[3] or not isinstance(row[4], bool) for row in parsed_codi)
                or len({row[0] for row in parsed_codi if row[4]}) != sum(row[4] for row in parsed_codi)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("Invalid PostgreSQL CoDi configurations") from None
    phone_settings = phone_settings or PhoneSettings.from_env(environ)
    config = auth_config or AuthConfig.from_env(environ)
    if phone_settings:
        config = replace(config, issuers=tuple(i for i in config.issuers if i.kind != "auth0"))
    private_enrollment = phone_settings is not None and phone_settings.send is None
    if not config.enabled and not phone_settings:
        raise RuntimeError("production runtime requires owner phone sign-in or at least one OIDC issuer")

    try:
        verify_conn = psycopg.connect(runtime.service_dsn, autocommit=True)
    except Exception as exc:
        raise RuntimeError(
            "production runtime cannot connect as the service login principal"
        ) from exc
    inventory_env = {**os.environ, **environ}
    inventory_enabled = _env_bool(inventory_env, "ABARPAY_INVENTORY_V2", False)
    receiving_enabled = inventory_enabled and _env_bool(inventory_env, "ABARPAY_INVENTORY_RECEIVING", False)
    inventory_tables = ("inventory_intents", "inventory_cases") if inventory_enabled else ()
    receiving_tables = (
        "purchase_order_lines", "receipt_lines", "purchase_suppliers", "purchase_invoices",
        "purchase_invoice_receipts", "purchase_invoice_lines",
    ) if receiving_enabled else ()
    try:
        _verify_invariants(verify_conn, inventory_tables + receiving_tables + (
            "fiado_reminders", "product_cost_history", "sale_item_costs", "margin_pilot_grants",
            "support_ticket_events", "support_intents", "pey_review_events",
        ))
        if receiving_enabled:
            verify_conn.execute("SELECT damaged_milli FROM receipt_lines LIMIT 0")
        if codi_tenant or parsed_codi:
            verify_conn.execute(
                "SELECT pey_bank_account_id, pey_qr_image, pey_intent, pey_last_checked_at, pey_configuration_id FROM sales LIMIT 0"
            )
        if phone_settings and not verify_conn.execute(
            "SELECT to_regclass('owner_auth.mobile_sessions')"
        ).fetchone()[0]:
            raise RuntimeError("apply 004_owner_phone.sql before enabling owner phone sign-in")
        if not verify_conn.execute("SELECT to_regclass('owner_auth.management_audit')").fetchone()[0]:
            raise RuntimeError("apply 014_console_operations.sql before enabling the console")
        if not verify_conn.execute(
            "SELECT to_regprocedure('owner_auth.change_tenant_status(uuid,text,uuid,text,text,text)')"
        ).fetchone()[0]:
            raise RuntimeError("apply 024_management_lifecycle.sql before enabling Management")
        if not verify_conn.execute(
            "SELECT to_regprocedure('public.lock_task_employee(uuid,uuid)')"
        ).fetchone()[0]:
            raise RuntimeError("apply 025_task_completion.sql before enabling employee task completion")
        if private_enrollment and not all(verify_conn.execute(
            """SELECT to_regclass('owner_auth.private_enrollments'),
                      to_regclass('owner_auth.employee_enrollments')"""
        ).fetchone()):
            raise RuntimeError("apply migrations 012 and 013 before enabling private enrollment")
    finally:
        verify_conn.close()

    try:
        pool = create_pool(runtime.service_dsn, min_size=1, max_size=10)
    except Exception as exc:
        raise RuntimeError("production runtime cannot open the service pool") from exc

    try:
        identity_store = PostgresIdentityStore(pool)
        onboarding_store = PostgresOnboardingStore(pool)
        token_validator = validator or TokenValidator(
            config.issuers,
            clock_skew_seconds=config.clock_skew_seconds,
            jwks_ttl_seconds=config.jwks_ttl_seconds,
        )

        owned_providers = []
        configs = {}
        active_configs = {}
        if codi_tenant:
            legacy_client = pey_client or PeyClient(codi_key)
            if pey_client is None:
                owned_providers.append(legacy_client)
            configs[None] = active_configs[codi_tenant] = CodiConfiguration(
                codi_tenant, None, legacy_client, codi_secret, legacy_account_label,
            )
        for tenant_id, config_id, api_key, secret, active, account_label in parsed_codi:
            provider = PeyClient(api_key)
            owned_providers.append(provider)
            configs[config_id] = CodiConfiguration(tenant_id, config_id, provider, secret, account_label)
            if active:
                active_configs[tenant_id] = configs[config_id]

        @asynccontextmanager
        async def lifespan(app: FastAPI) -> Iterator[None]:
            try:
                yield
            finally:
                for provider in owned_providers:
                    provider.close()
                onboarding_store.close()
                identity_store.close()
                pool.close()

        app = FastAPI(
            title="Abarpay (production)",
            version="1.0.0",
            lifespan=lifespan,
        )
        runtime_settings = settings or Settings.from_env()
        # The staff control plane is deliberately separate from merchant data
        # and merchant sessions. Keep its credential store on a dedicated path
        # even though the current PlatformAuth implementation uses SQLite.
        platform_db = environ.get("ABARPAY_PLATFORM_DB", "").strip()
        runtime_settings = replace(
            runtime_settings,
            db_path=(
                Path(platform_db).expanduser()
                if platform_db
                else runtime_settings.db_path.with_name("platform-auth.db")
            ),
        )
        app.state.settings = runtime_settings
        app.state.pool = pool
        app.state.private_owner_enrollment = private_enrollment
        app.state.codi_active = active_configs
        app.state.codi_configurations = configs
        app.state.inventory_v2 = inventory_enabled
        app.state.inventory_receiving = receiving_enabled
        app.state.identity_store = identity_store
        app.state.onboarding_store = onboarding_store
        app.state.onboarding_service = OnboardingService(onboarding_store)

        register_auth_routes(
            app,
            store=identity_store,
            validator=token_validator,
            auth_config=config,
            owner_archive=True,
        )
        if phone_settings:
            register_phone(app, PhoneAuth(pool, phone_settings))
        register_business_routes(app, pool)
        app.include_router(till_router)
        app.state.margin_reporting = _env_bool(inventory_env, "ABARPAY_MARGIN_REPORTING", True)
        app.include_router(owner_operations_router)
        app.include_router(owner_support_router)
        app.include_router(margin_report_router)
        app.include_router(codi_router)
        app.include_router(employee_operations_router)
        app.include_router(mobile_fiado_router)
        app.include_router(private_employee_router)
        app.get("/unirse", include_in_schema=False)(enrollment_page)
        app.include_router(mobile_inventory_router)
        app.include_router(mobile_receiving_router)
        app.include_router(browser_receiving_router)
        app.add_exception_handler(OnboardingError, _onboarding_error_handler)
        app.include_router(signup_router)
        app.include_router(health_router)
        app.include_router(console_router)
        app.include_router(invite_router)
        register_platform_routes(app)
        register_landing_routes(app, postgres=True)
        app.get("/", include_in_schema=False)(landing_page_response)
        logger.info("production runtime initialized: PostgreSQL verified, RLS enforced")
        return app
    except Exception:
        pool.close()
        raise
