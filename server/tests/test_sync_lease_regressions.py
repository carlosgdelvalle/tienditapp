"""Regression tests for the SQLite offline-lease occurredAt invariant."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import sync_routes
from server.sync_routes import LEASE_TTL_SECONDS
from server.tests.test_sync import (
    OWNER_A,
    PRODUCT_A,
    STORE_A,
    TENANT_A,
    evtid,
    get_lease,
    sale_event,
    seed_store,
    store_totals,
    sync_events,
)

pytestmark = pytest.mark.usefixtures("staff")

NOW = 1_800_000_000
DEVICE_ID = "device-a"


@pytest.fixture
def sync_client(app):
    sync_routes.register(app)
    with TestClient(app) as test_client:
        yield test_client


def _clock(monkeypatch, now: int):
    clock = SimpleNamespace(now=now)
    monkeypatch.setattr(
        sync_routes, "time", SimpleNamespace(time=lambda: clock.now)
    )
    return clock


def _event(lease: dict, sequence: int, occurred_at: int) -> dict:
    return sale_event(
        DEVICE_ID,
        TENANT_A,
        STORE_A,
        sequence,
        evtid(sequence),
        occurred_at,
        PRODUCT_A,
        employee_id=OWNER_A,
        qty_milli=1000,
        cash_received_cents=5000,
    )


def test_occurred_at_before_lease_is_rejected(sync_client, db, monkeypatch):
    _clock(monkeypatch, NOW)
    seed_store(db, STORE_A, OWNER_A, "Doña Aurora", PRODUCT_A)
    lease = get_lease(sync_client, TENANT_A, STORE_A, DEVICE_ID)

    result = sync_events(
        sync_client, lease, [_event(lease, 1, lease["issuedAt"] - 1)]
    )

    ack = result["acks"][0]
    assert ack["applied"] is False
    assert ack["error"] == "occurred_before_lease"
    assert store_totals(db, STORE_A)["salesCount"] == 0
    assert db.execute("SELECT COUNT(*) FROM outbox_applied").fetchone()[0] == 0


def test_occurred_at_allows_thirty_seconds_skew_but_not_more(
    sync_client, db, monkeypatch
):
    _clock(monkeypatch, NOW)
    seed_store(db, STORE_A, OWNER_A, "Doña Aurora", PRODUCT_A)
    lease = get_lease(sync_client, TENANT_A, STORE_A, DEVICE_ID)

    result = sync_events(
        sync_client,
        lease,
        [_event(lease, 1, NOW + 30), _event(lease, 2, NOW + 31)],
    )

    boundary, future = result["acks"]
    assert boundary["applied"] is True
    assert future["applied"] is False
    assert future["error"] == "occurred_at_in_future"
    assert store_totals(db, STORE_A)["salesCount"] == 1
    assert db.execute("SELECT COUNT(*) FROM outbox_applied").fetchone()[0] == 1


def test_event_at_expiry_boundary_synchronizes_after_lease_expiry(
    sync_client, db, monkeypatch
):
    clock = _clock(monkeypatch, NOW - LEASE_TTL_SECONDS - 60)
    seed_store(db, STORE_A, OWNER_A, "Doña Aurora", PRODUCT_A)
    lease = get_lease(sync_client, TENANT_A, STORE_A, DEVICE_ID)
    assert lease["expiresAt"] == NOW - 60
    clock.now = NOW

    result = sync_events(
        sync_client, lease, [_event(lease, 1, lease["expiresAt"])]
    )

    assert result["acks"][0]["applied"] is True
    assert store_totals(db, STORE_A)["salesCount"] == 1


def test_pre_expiry_event_replays_idempotently_after_lease_expiry(
    sync_client, db, monkeypatch
):
    clock = _clock(monkeypatch, NOW - LEASE_TTL_SECONDS - 120)
    seed_store(db, STORE_A, OWNER_A, "Doña Aurora", PRODUCT_A)
    lease = get_lease(sync_client, TENANT_A, STORE_A, DEVICE_ID)
    event = _event(lease, 1, lease["expiresAt"] - 10)
    clock.now = NOW

    first = sync_events(sync_client, lease, [event])
    assert first["acks"][0]["applied"] is True
    totals = store_totals(db, STORE_A)

    replay = sync_events(sync_client, lease, [event])
    ack = replay["acks"][0]
    assert ack["applied"] is False
    assert ack["duplicate"] is True
    assert ack["receipt"] == first["acks"][0]["receipt"]
    assert store_totals(db, STORE_A) == totals
    assert db.execute("SELECT COUNT(*) FROM outbox_applied").fetchone()[0] == 1
