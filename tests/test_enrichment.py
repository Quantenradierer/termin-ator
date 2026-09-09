from __future__ import annotations

import datetime as _dt

import pytest

from restaurant_bot.db import ENRICHMENT_OK, Database
from restaurant_bot.enrichment import _clean_periods, _payload_to_meta
from restaurant_bot.enrichment_worker import EnrichmentWorker

NOW = _dt.datetime(2026, 2, 1, 12, 0, tzinfo=_dt.UTC)

_FULL_PAYLOAD = {
    "identified": True,
    "canonical_name": "San Burrito",
    "address": "Osterstraße 1, 20259 Hamburg",
    "city": "Hamburg",
    "country": "Germany",
    "area": "Eimsbüttel",
    "latitude": 53.57,
    "longitude": 9.95,
    "category": "Mexikanisch · Street-Food",
    "opening_hours": [
        {"open": {"day": 5, "time": "1130"}, "close": {"day": 5, "time": "2130"}},
        {"open": {"day": 6, "time": "1130"}, "close": None},
    ],
    "website_url": "https://www.san-burrito.de/",
    "booking_url": None,
    "phone": "+49 40 123456",
    "price_range": "€€",
    "rating": 4.1,
    "description": "Kleiner Laden für Burritos und Tacos.",
    "source_url": "https://www.san-burrito.de/",
    "permanently_closed": False,
}


# --- pure parsing -------------------------------------------------------
def test_payload_to_meta_identified() -> None:
    meta = _payload_to_meta(_FULL_PAYLOAD)
    assert meta.status == ENRICHMENT_OK
    assert meta.canonical_name == "San Burrito"
    assert meta.area == "Eimsbüttel"
    assert meta.rating == 4.1
    assert meta.permanently_closed is False
    assert meta.opening_hours == [
        {"open": {"day": 5, "time": "1130"}, "close": {"day": 5, "time": "2130"}},
        {"open": {"day": 6, "time": "1130"}, "close": None},
    ]


def test_payload_to_meta_not_identified() -> None:
    meta = _payload_to_meta({"identified": False, "canonical_name": None})
    assert meta.status == ENRICHMENT_OK
    assert meta.canonical_name is None
    assert meta.opening_hours is None
    assert meta.permanently_closed is False


def test_clean_periods_drops_malformed() -> None:
    raw = [
        {"open": {"day": 1, "time": "1800"}, "close": {"day": 1, "time": "2300"}},
        {"open": {"day": 2}},  # no time
        "nope",
        {"close": {"day": 3, "time": "2300"}},  # no open
    ]
    assert _clean_periods(raw) == [
        {"open": {"day": 1, "time": "1800"}, "close": {"day": 1, "time": "2300"}}
    ]
    assert _clean_periods("not a list") is None
    assert _clean_periods([]) is None


# --- persistence ------------------------------------------------------
async def test_apply_enrichment_persists_fields(db: Database) -> None:
    r = await db.add_restaurant("San Burrito", now=NOW)
    assert r.enrichment is not None and r.enrichment.status == "pending"

    updated = await db.apply_enrichment(
        r.id, _payload_to_meta(_FULL_PAYLOAD), now=NOW, raw_response="{...}"
    )
    assert updated.enrichment is not None
    assert updated.enrichment.status == ENRICHMENT_OK
    assert updated.enrichment.category == "Mexikanisch · Street-Food"
    assert updated.enrichment.rating == 4.1
    assert updated.active is True

    # survives a fresh read / round-trips the opening-hours JSON
    reread = await db.get_restaurant(r.id)
    assert reread.enrichment.opening_hours[0]["open"]["time"] == "1130"


async def test_apply_enrichment_retires_permanently_closed(db: Database) -> None:
    r = await db.add_restaurant("Zombie Diner", now=NOW)
    meta = _payload_to_meta({**_FULL_PAYLOAD, "permanently_closed": True})

    updated = await db.apply_enrichment(r.id, meta, now=NOW, raw_response="{}")
    assert updated.active is False
    assert updated.retired_at is not None
    assert updated.visit_date is None  # not a "visited" retirement

    assert [x.id for x in await db.list_active()] == []
    retired = await db.list_retired()
    assert [x.id for x in retired] == [r.id]


async def test_list_pending_enrichment_respects_retry_budget(db: Database) -> None:
    r = await db.add_restaurant("Flaky Place", now=NOW)
    ids = lambda rows: [x.id for x in rows]  # noqa: E731

    assert ids(await db.list_pending_enrichment(max_attempts=3)) == [r.id]
    for expected_still_listed in (True, True, False):
        await db.mark_enrichment_failed(r.id)
        listed = ids(await db.list_pending_enrichment(max_attempts=3))
        assert (r.id in listed) is expected_still_listed


async def test_reactivate_requeues_enrichment(db: Database) -> None:
    r = await db.add_restaurant("Comeback Grill", now=NOW)
    await db.apply_enrichment(
        r.id,
        _payload_to_meta({**_FULL_PAYLOAD, "permanently_closed": True}),
        now=NOW,
        raw_response="{}",
    )
    assert (await db.get_restaurant(r.id)).active is False

    await db.reactivate(r.id)
    back = await db.get_restaurant(r.id)
    assert back.active is True
    assert back.enrichment.status == "pending"
    assert back.enrichment.attempts == 0
    assert back.enrichment.permanently_closed is False
    assert [x.id for x in await db.list_pending_enrichment(max_attempts=3)] == [r.id]


# --- worker ---------------------------------------------------------
class _FakeEnricher:
    def __init__(self, result=None, *, boom: bool = False) -> None:
        self._result = result
        self._boom = boom
        self.calls: list[str] = []

    async def lookup(self, query: str):
        self.calls.append(query)
        if self._boom:
            raise RuntimeError("api exploded")
        return self._result, "{raw}"

    async def aclose(self) -> None:
        pass


async def test_worker_reconcile_applies_result(db: Database, config) -> None:
    r = await db.add_restaurant("San Burrito", now=NOW)
    fake = _FakeEnricher(_payload_to_meta(_FULL_PAYLOAD))
    worker = EnrichmentWorker(db, config, enricher=fake)

    await worker.reconcile()

    assert fake.calls == ["San Burrito"]
    got = await db.get_restaurant(r.id)
    assert got.enrichment.status == ENRICHMENT_OK
    assert got.enrichment.canonical_name == "San Burrito"
    # a second reconcile does not re-look-up an already-ok row
    await worker.reconcile()
    assert fake.calls == ["San Burrito"]


async def test_worker_marks_failed_and_stops_after_budget(db: Database, config) -> None:
    await db.add_restaurant("Broken", now=NOW)
    fake = _FakeEnricher(boom=True)
    worker = EnrichmentWorker(db, config, enricher=fake)

    for _ in range(5):
        await worker.reconcile()

    assert len(fake.calls) == 3  # MAX_ENRICHMENT_ATTEMPTS
    row = (await db.list_retired()) + (await db.list_active())
    assert row[0].enrichment.status == "failed"
    assert row[0].enrichment.attempts == 3


@pytest.mark.parametrize("identified", [True, False])
async def test_worker_empty_result_is_ok_no_retry(db: Database, config, identified: bool) -> None:
    await db.add_restaurant("Maybe Real", now=NOW)
    payload = _FULL_PAYLOAD if identified else {"identified": False}
    worker = EnrichmentWorker(db, config, enricher=_FakeEnricher(_payload_to_meta(payload)))

    await worker.reconcile()

    active = await db.list_active()
    assert active[0].enrichment.status == ENRICHMENT_OK
    assert active[0].enrichment.attempts == 0
