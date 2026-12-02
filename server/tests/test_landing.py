"""Public landing: honest pre-launch states and bounded anonymous interest."""

from __future__ import annotations

import re
import sqlite3

from fastapi.testclient import TestClient

from server.main import create_app
from server.tests.fakes import FakePey


def test_landing_has_no_fake_consent_dead_export_or_unverified_fee_claim(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "sin recargo de Abarpay por transacción" in page.text
    assert "sin comisión por transacción" not in page.text
    assert 'id="data-toggle"' not in page.text
    assert 'id="leave-pilot"' not in page.text
    assert "descargar-historial" not in page.text
    assert "onclick=\"return false;\"" not in page.text
    assert "Un registro anónimo de interés tampoco es consentimiento" in page.text


def test_landing_serves_all_illustrations_and_responsive_variants(client):
    page = client.get("/")
    illustrations = re.findall(r'<img\b[^>]*>', page.text)
    assert len(illustrations) == 13
    sources = re.findall(r'<img\b[^>]*\bsrc="(landing/imagenes/[\w-]+\.webp)"', page.text)
    assert len(sources) == len(illustrations)
    assert len(set(sources)) == 11
    variants = re.findall(r'(landing/imagenes/[\w-]+\.webp) \d+w', page.text)
    for path in set(sources + variants):
        response = client.get("/" + path)
        assert response.status_code == 200, path
        assert response.headers["content-type"] == "image/webp", path
        assert response.content[8:12] == b"WEBP", path


def test_entrar_does_not_display_a_decorative_auth_code(client):
    page = client.get("/entrar")
    assert page.status_code == 200
    assert "todavía no genera códigos QR ni códigos manuales" in page.text
    assert 'class="code"' not in page.text
    assert "consola demo con PIN" in page.text


def test_interest_is_durable_and_exact_retry_is_not_duplicated(settings):
    payload = {
        "interest": "apk",
        "interestId": "interest-test-0001",
        "utm_source": "pytest",
        "utm_campaign": "landing",
    }
    with TestClient(create_app(settings=settings, pey_client=FakePey())) as first:
        page = first.get("/empezar?interes=apk")
        assert re.search(r"name='interestId' value='[A-Za-z0-9_-]{16,64}'", page.text)
        created = first.post("/api/landing/interest", data=payload)
        assert created.status_code == 200
        assert created.json()["duplicate"] is False
        assert "no permite contactarte" in created.json()["message"]

    # A new application instance simulates a process restart over the same DB.
    with TestClient(create_app(settings=settings, pey_client=FakePey())) as second:
        repeated = second.post("/api/landing/interest", data=payload)
        assert repeated.status_code == 200
        assert repeated.json()["duplicate"] is True

    conn = sqlite3.connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT interest, utms_json, variant, simulated FROM landing_interest"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [("apk", '{"utm_campaign":"landing","utm_source":"pytest"}', "full", 1)]


def test_interest_id_cannot_be_reused_for_another_payload(client):
    interest_id = "interest-test-0002"
    first = client.post(
        "/api/landing/interest",
        data={"interest": "apk", "interestId": interest_id},
    )
    assert first.status_code == 200
    conflict = client.post(
        "/api/landing/interest",
        data={"interest": "control", "interestId": interest_id},
    )
    assert conflict.status_code == 409


def test_interest_stores_only_allowlisted_bounded_fields(client, settings):
    response = client.post(
        "/api/landing/interest",
        data={
            "interest": "control",
            "interestId": "interest-test-0003",
            "utm_source": "x" * 500,
            "note": "not-retained",
            "email": "not-retained@example.invalid",
        },
    )
    assert response.status_code == 200
    conn = sqlite3.connect(settings.db_path)
    try:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(landing_interest)")
        }
        raw = conn.execute(
            "SELECT utms_json FROM landing_interest WHERE id = ?",
            ("interest-test-0003",),
        ).fetchone()[0]
    finally:
        conn.close()
    assert columns == {"id", "interest", "utms_json", "variant", "created_at", "simulated"}
    assert "not-retained" not in raw
    assert raw == '{"utm_source":"' + "x" * 200 + '"}'


def test_interest_rejects_oversized_body_before_writing(client, settings):
    response = client.post(
        "/api/landing/interest",
        content="utm_source=" + "x" * (16 * 1024),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 413
    conn = sqlite3.connect(settings.db_path)
    try:
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'landing_interest'"
        ).fetchone()
    finally:
        conn.close()
    assert exists is None


def test_interest_rate_limit_is_per_application_instance(client):
    for index in range(10):
        response = client.post(
            "/api/landing/interest",
            data={"interest": "apk", "interestId": f"interest-rate-{index:04d}"},
        )
        assert response.status_code == 200
    blocked = client.post("/api/landing/interest", data={"interest": "apk"})
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "60"


def test_browser_interest_submission_returns_a_readable_page(client):
    response = client.post(
        "/api/landing/interest",
        data={"interest": "apk", "interestId": "interest-html-0001"},
        headers={"Accept": "text/html"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<h1>Interés registrado</h1>" in response.text
    assert "Volver a Abarpay" in response.text
