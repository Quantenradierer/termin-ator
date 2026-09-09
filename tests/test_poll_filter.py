"""`/start-poll` drops restaurants that are shut on the dinner date (T21 / Q9, Q10, Q13)."""

from __future__ import annotations

import datetime as _dt

from restaurant_bot.commands.poll import _open_on
from restaurant_bot.db import Restaurant, RestaurantEnrichment

FRIDAY = _dt.date(2026, 2, 13)


def _restaurant(rid: int, text: str, *, hours=None, closed=False, status="ok") -> Restaurant:
    return Restaurant(
        id=rid,
        text=text,
        text_norm=text.casefold(),
        weight=1.0,
        active=True,
        created_at="2026-02-01T00:00:00+00:00",
        retired_at=None,
        visit_date=None,
        enrichment=RestaurantEnrichment(
            status=status,
            attempts=0,
            opening_hours=hours,
            permanently_closed=closed,
        ),
    )


def _win(open_day: int) -> list[dict]:
    return [{"open": {"day": open_day, "time": "1700"}, "close": {"day": open_day, "time": "2300"}}]


def test_pool_keeps_open_and_unknown_drops_closed() -> None:
    open_fri = _restaurant(1, "Open", hours=_win(5))  # Friday
    closed_fri = _restaurant(2, "Closed", hours=_win(2))  # Tuesday only
    no_hours = _restaurant(3, "Unknown", hours=None)
    no_enrichment = Restaurant(
        id=4,
        text="Pending",
        text_norm="pending",
        weight=1.0,
        active=True,
        created_at="2026-02-01T00:00:00+00:00",
        retired_at=None,
        visit_date=None,
        enrichment=None,
    )
    permanently = _restaurant(5, "Gone", hours=None, closed=True)

    pool = [
        r
        for r in (open_fri, closed_fri, no_hours, no_enrichment, permanently)
        if _open_on(r, FRIDAY)
    ]
    assert [r.id for r in pool] == [1, 3, 4]  # closed-on-Friday and permanently-closed removed
