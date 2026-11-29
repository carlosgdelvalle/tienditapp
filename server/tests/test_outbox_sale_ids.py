"""Stable, non-lossy sale folios derived from idempotency keys."""

from __future__ import annotations

import pytest

from server.outbox import sale_id_from_event


@pytest.mark.parametrize(
    "event_id",
    [
        "01HXEVT0000000000000000001",
        "01hxevt0000000000000000001",
    ],
)
def test_normal_ulid_like_ids_keep_legacy_folio(event_id):
    assert sale_id_from_event(event_id) == (
        "sale_01hxevt0000000000000000001"
    )


@pytest.mark.parametrize("event_id", ["!!!", "---", "...", "", "a-b", "ab", "a_b"])
def test_every_non_ulid_key_is_deterministic(event_id):
    first = sale_id_from_event(event_id)
    assert first == sale_id_from_event(event_id)
    assert first.startswith("sale_evt_")


def test_distinct_keys_do_not_collide_after_punctuation_normalization():
    keys = ["a-b", "ab", "a_b", "a b", "A-B", "!!!", "???", "---"]
    folios = [sale_id_from_event(key) for key in keys]
    assert len(set(folios)) == len(keys)
    assert sale_id_from_event("a-b") != sale_id_from_event("ab")
