"""Separate Abarpay staff control plane in the PostgreSQL runtime."""

from __future__ import annotations

import secrets

from fastapi.testclient import TestClient

from server.runtime import create_production_app
from server.tests.test_runtime_pg import (
    _prod_env,
    build_validator,
    migrated_dsn,  # noqa: F401 - fixture
    pg_cluster,  # noqa: F401 - fixture dependency
    prod_config,
)


def test_staff_login_is_separate_from_merchant_console(migrated_dsn, tmp_path, monkeypatch):
    password = secrets.token_urlsafe(24)
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_EMAIL", "owner@abarpay.test")
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_PASSWORD", password)
    monkeypatch.setenv("ABARPAY_PLATFORM_ADMIN_NAME", "Equipo QA")
    platform_db = tmp_path / "platform-control.db"
    monkeypatch.setenv("ABARPAY_PLATFORM_DB", str(platform_db))

    app = create_production_app(
        env={**_prod_env(migrated_dsn), "ABARPAY_PLATFORM_DB": str(platform_db)},
        auth_config=prod_config(),
        validator=build_validator(),
    )
    assert app.state.settings.db_path == platform_db

    with TestClient(app) as client:
        page = client.get("/platform")
        assert page.status_code == 200
        assert "Acceso del equipo Abarpay" in page.text
        assert "la consola de tu tienda" in page.text

        configured = client.get("/api/platform/auth/me").json()
        assert configured["configured"] is True
        assert configured["authenticated"] is False

        wrong = client.post(
            "/api/platform/auth/login",
            json={"email": "owner@abarpay.test", "password": "incorrect"},
        )
        assert wrong.status_code == 401

        logged = client.post(
            "/api/platform/auth/login",
            json={"email": "owner@abarpay.test", "password": password},
        )
        assert logged.status_code == 200, logged.text
        staff = logged.json()["staff"]
        assert staff["role"] == "owner"
        assert staff["mustChangePassword"] is True

        # The platform cookie grants staff access only; it is not a merchant
        # session and cannot open tenant data through /api/tenant.
        assert client.get("/api/platform/ingresos").status_code == 403
        assert client.get("/api/tenant").status_code == 401
