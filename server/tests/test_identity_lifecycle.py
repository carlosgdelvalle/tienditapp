"""Identity lifecycle and owner-console authentication contract regressions.

SIMULADO identity only: local JWTs and the in-memory store; no network or real
credentials are used.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server.identity import SESSION_HEADER_NAME
from server.tests.test_auth import (
    auth0_claims,
    make_app,
    make_token,
    owner_bearer,
    seed_owner,
    select_store,
)


def _set_tenant_status(store, tenant_id: str, status: str) -> None:
    store.tenants[tenant_id] = replace(store.tenants[tenant_id], status=status)


def _employee_session(client: TestClient, store, clock) -> tuple[str, str, dict]:
    store.seed_tenant(
        tenant_id="t_employee",
        slug="employee",
        name="Tienda Empleados",
        store_id="store-employee",
    )
    token = make_token(auth0_claims("employee-logout", clock))
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/me/memberships", headers=bearer).status_code == 200
    user = store.find_user("auth0", "employee-logout")
    assert user is not None
    store.upsert_membership(user.id, "t_employee", "employee", True, True, True, True)
    selected = client.post(
        "/api/session/store", json={"tenantId": "t_employee"}, headers=bearer
    )
    assert selected.status_code == 200, selected.text
    return selected.json()["csrfToken"], selected.json()["sessionToken"], bearer


def test_memberships_accept_a_valid_cookie_and_keep_verified_bearer_support():
    client, store, clock = make_app()
    assert client.get("/api/me/memberships").status_code == 401

    token, user_id = owner_bearer(client, store, clock, "cookie-owner", "t_A")
    seed_owner(store, user_id, "t_B", name="Tienda B")
    select_store(client, token, "t_A")

    # This is the owner console request: same-origin cookie, no Authorization.
    cookie_response = client.get("/api/me/memberships")
    assert cookie_response.status_code == 200, cookie_response.text
    assert {item["tenantId"] for item in cookie_response.json()["items"]} == {
        "t_A",
        "t_B",
    }

    # Existing API clients keep the exact bearer-only behavior without a cookie.
    client.cookies.clear()
    bearer_response = client.get(
        "/api/me/memberships", headers={"Authorization": f"Bearer {token}"}
    )
    assert bearer_response.status_code == 200, bearer_response.text
    assert {item["tenantId"] for item in bearer_response.json()["items"]} == {
        "t_A",
        "t_B",
    }


def test_owner_console_store_switch_response_matches_browser_contract():
    # Pin the assertions below to the fields the shipped browser actually reads.
    console = (
        Path(__file__).resolve().parents[1] / "static" / "owner-console.html"
    ).read_text()
    assert "session.tenant.id" in console
    assert "session.csrfToken" in console
    assert "showStore(session.tenant)" in console

    client, store, clock = make_app()
    token, user_id = owner_bearer(client, store, clock, "browser-owner", "t_A")
    seed_owner(store, user_id, "t_B", name="Tienda B")
    old_csrf = select_store(client, token, "t_A")
    old_session_token = client.cookies.get("abarpay_session")
    assert old_session_token

    switched = client.post(
        "/api/session/store",
        json={"tenantId": "t_B"},
        headers={"X-CSRF-Token": old_csrf},
    )
    assert switched.status_code == 200, switched.text
    session = switched.json()
    assert set(session) == {"sessionToken", "expiresAt", "csrfToken", "tenant"}

    # These are the exact assignments and rendering inputs in owner-console.html.
    browser_auth = {"tenantId": session["tenant"]["id"], "csrf": session["csrfToken"]}
    assert browser_auth == {"tenantId": "t_B", "csrf": session["csrfToken"]}
    assert session["tenant"]["name"] == "Tienda B"
    assert session["tenant"]["timezone"] == "America/Mexico_City"
    assert session["tenant"]["status"] == "active"
    assert session["tenant"]["store"]["name"] == "Tienda B"
    assert session["tenant"] == client.get("/api/tenant").json()

    # Rotation revoked the old cookie token and the new cookie works by itself.
    old_client = TestClient(client.app)
    old_session = old_client.get(
        "/api/tenant", headers={SESSION_HEADER_NAME: old_session_token}
    )
    assert old_session.status_code == 401
    memberships = client.get("/api/me/memberships")
    assert memberships.status_code == 200, memberships.text


def test_cookie_store_switch_requires_csrf_and_never_downgrades_invalid_bearer():
    client, store, clock = make_app()
    token, user_id = owner_bearer(client, store, clock, "csrf-owner", "t_A")
    seed_owner(store, user_id, "t_B", name="Tienda B")
    csrf = select_store(client, token, "t_A")

    for headers in ({}, {"X-CSRF-Token": "wrong"}):
        rejected = client.post(
            "/api/session/store", json={"tenantId": "t_B"}, headers=headers
        )
        assert rejected.status_code == 403
        assert rejected.json()["detail"] == "Token CSRF inválido"
        assert client.get("/api/tenant").json()["id"] == "t_A"

    # A bad explicit credential must not fall back to the otherwise valid cookie.
    invalid_bearer = client.post(
        "/api/session/store",
        json={"tenantId": "t_B"},
        headers={"Authorization": "Bearer invalid", "X-CSRF-Token": csrf},
    )
    assert invalid_bearer.status_code == 401
    assert client.get("/api/tenant").json()["id"] == "t_A"

    # Backward compatibility: verified bearer requests need no cookie CSRF token,
    # even when TestClient also sends the ambient cookie.
    bearer_switch = client.post(
        "/api/session/store",
        json={"tenantId": "t_B"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert bearer_switch.status_code == 200, bearer_switch.text
    assert bearer_switch.json()["tenant"]["id"] == "t_B"


def test_employee_can_log_out_with_cookie_csrf_even_after_tenant_suspension():
    client, store, clock = make_app()
    csrf, _, _ = _employee_session(client, store, clock)

    # Employee sessions remain excluded from owner-only operations.
    assert client.get("/api/tenant/members").status_code == 403
    assert client.post("/api/session/logout").status_code == 403
    assert client.get("/api/tenant").status_code == 200

    # Logout deliberately does not depend on tenant/membership selectability.
    _set_tenant_status(store, "t_employee", "suspended")
    assert client.get("/api/tenant").status_code == 403
    logged_out = client.post(
        "/api/session/logout", headers={"X-CSRF-Token": csrf}
    )
    assert logged_out.status_code == 204, logged_out.text
    assert client.cookies.get("abarpay_session") is None
    assert client.get("/api/tenant").status_code == 401


def test_employee_explicit_session_header_can_log_out_without_csrf():
    client, store, clock = make_app()
    _, session_token, _ = _employee_session(client, store, clock)
    client.cookies.clear()

    logged_out = client.post(
        "/api/session/logout", headers={SESSION_HEADER_NAME: session_token}
    )
    assert logged_out.status_code == 204, logged_out.text
    assert (
        client.get("/api/tenant", headers={SESSION_HEADER_NAME: session_token}).status_code
        == 401
    )


def test_inactive_membership_cannot_be_selected_or_keep_an_existing_session():
    client, store, clock = make_app()
    token, user_id = owner_bearer(client, store, clock, "inactive-owner", "t_A")
    select_store(client, token, "t_A")
    updated = store.update_membership(user_id, "t_A", active=False)
    assert updated is not None and updated.active is False

    selected = client.post(
        "/api/session/store",
        json={"tenantId": "t_A"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert selected.status_code == 403
    assert selected.json()["detail"] == "No tienes acceso a esa tienda"
    assert client.get("/api/tenant").status_code == 403
    memberships = client.get(
        "/api/me/memberships", headers={"Authorization": f"Bearer {token}"}
    )
    assert memberships.json()["items"] == []


@pytest.mark.parametrize("status", ["active", "suspended", "closed"])
def test_tenant_status_controls_selection_memberships_and_require_session(status: str):
    client, store, clock = make_app()
    token, _ = owner_bearer(client, store, clock, f"owner-{status}", "t_A")
    select_store(client, token, "t_A")
    _set_tenant_status(store, "t_A", status)

    selected = client.post(
        "/api/session/store",
        json={"tenantId": "t_A"},
        headers={"Authorization": f"Bearer {token}"},
    )
    current = client.get("/api/tenant")
    memberships = client.get(
        "/api/me/memberships", headers={"Authorization": f"Bearer {token}"}
    )

    if status == "active":
        assert selected.status_code == 200, selected.text
        assert selected.json()["tenant"]["status"] == "active"
        assert current.status_code == 200
        assert [item["tenantId"] for item in memberships.json()["items"]] == ["t_A"]
        return

    assert selected.status_code == 403
    assert selected.json()["detail"] == "No tienes acceso a esa tienda"
    assert current.status_code == 403
    assert current.json()["detail"] == "No tienes acceso a esa tienda"
    assert memberships.json()["items"] == []

    # A known non-active tenant is indistinguishable from an unknown tenant id.
    unknown = client.post(
        "/api/session/store",
        json={"tenantId": "does-not-exist"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert unknown.status_code == selected.status_code
    assert unknown.json() == selected.json()
