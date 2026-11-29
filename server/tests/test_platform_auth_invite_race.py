"""Concurrency regression for one-time platform staff invitations."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from server.db import connect
from server.main import create_app
from server.platform_auth import COOKIE_NAME, verify_password


def test_concurrent_invite_acceptance_has_one_session_and_password(
    settings, fake_pey, monkeypatch
):
    monkeypatch.delenv("ABARPAY_PLATFORM_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ABARPAY_PLATFORM_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ABARPAY_PLATFORM_ADMIN_NAME", raising=False)
    app = create_app(settings=settings, pey_client=fake_pey)
    store = app.state.platform_auth

    with TestClient(app):
        owner = store.create_owner(
            email="owner@example.test", name="Owner", password="OwnerPassword123"
        )
        token, _ = store.invite(
            email="staff@example.test",
            name="Staff",
            role="operations",
            actor=owner,
        )

        # Both requests must complete the optimistic preview before either can
        # enter the write transaction. This deterministically exercises the
        # stale-preview race instead of relying on thread scheduling.
        original_preview = store.invite_preview
        previews_ready = threading.Barrier(2)

        def synchronized_preview(invite_token: str):
            preview = original_preview(invite_token)
            previews_ready.wait(timeout=10)
            return preview

        monkeypatch.setattr(store, "invite_preview", synchronized_preview)

        clients = [TestClient(app), TestClient(app)]
        passwords = ["FirstPassword123", "SecondPassword456"]
        names = ["First acceptance", "Second acceptance"]

        def accept(index: int):
            response = clients[index].post(
                "/api/platform/team/invites/" + token,
                json={"name": names[index], "password": passwords[index]},
            )
            return response, clients[index].cookies.get(COOKIE_NAME)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(accept, range(2)))

        assert sorted(response.status_code for response, _ in results) == [200, 410]
        winner = next(
            index for index, (response, _) in enumerate(results)
            if response.status_code == 200
        )
        loser = 1 - winner
        losing_response, losing_session = results[loser]
        assert losing_response.status_code == 410
        assert store.session_staff(losing_session) is None

        winning_response, winning_session = results[winner]
        assert winning_response.json()["staff"]["name"] == names[winner]
        assert winning_session is not None
        assert store.session_staff(winning_session).id == owner.id.replace(
            owner.id, winning_response.json()["staff"]["id"]
        )

        conn = connect(settings.db_path)
        try:
            staff = conn.execute(
                "SELECT * FROM platform_staff WHERE email = ?",
                ("staff@example.test",),
            ).fetchone()
            sessions = conn.execute(
                "SELECT * FROM platform_sessions WHERE staff_id = ?",
                (staff["id"],),
            ).fetchall()
            invite = conn.execute(
                "SELECT * FROM platform_invites WHERE staff_id = ?",
                (staff["id"],),
            ).fetchone()
        finally:
            conn.close()

        assert staff["name"] == names[winner]
        assert staff["active"] == 1
        assert len(sessions) == 1
        assert invite["used_at"] is not None
        password_matches = [
            verify_password(password, staff["password_hash"])
            for password in passwords
        ]
        assert password_matches[winner] is True
        assert password_matches[loser] is False
