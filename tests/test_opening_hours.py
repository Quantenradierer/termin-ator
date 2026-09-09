from __future__ import annotations

import datetime as _dt

import pytest

from restaurant_bot.core.opening_hours import has_known_hours, is_open_at, is_open_on

# day 0 = Sunday ... 6 = Saturday (Google convention)
FRI = _dt.date(2026, 2, 13)  # a Friday
SAT = _dt.date(2026, 2, 14)
SUN = _dt.date(2026, 2, 15)
MON = _dt.date(2026, 2, 16)


def _p(od, ot, cd, ct):
    return {"open": {"day": od, "time": ot}, "close": {"day": cd, "time": ct}}


def test_unknown_hours_count_as_open() -> None:
    assert is_open_on(None, FRI) is True
    assert is_open_on([], FRI) is True
    assert has_known_hours(None) is False
    assert has_known_hours([{"open": {"day": 5, "time": "1800"}, "close": None}]) is True


def test_plain_evening_window() -> None:
    hours = [_p(5, "1700", 5, "2300")]  # Friday 17:00-23:00
    assert is_open_on(hours, FRI) is True  # 19:00 -> open
    assert is_open_on(hours, SAT) is False  # nothing on Saturday
    assert is_open_at(hours, _dt.datetime(2026, 2, 13, 23, 30)) is False  # after close


def test_closed_on_the_dinner_day() -> None:
    hours = [_p(2, "1800", 2, "2200"), _p(3, "1800", 3, "2200")]  # Tue/Wed only
    assert is_open_on(hours, FRI) is False


def test_overnight_period_crosses_midnight() -> None:
    hours = [_p(5, "2000", 6, "0300")]  # Fri 20:00 -> Sat 03:00
    assert is_open_at(hours, _dt.datetime(2026, 2, 14, 1, 0)) is True  # Sat 01:00 still open
    assert is_open_at(hours, _dt.datetime(2026, 2, 14, 4, 0)) is False


def test_period_wraps_past_sunday_midnight() -> None:
    hours = [_p(6, "2000", 0, "0200")]  # Sat 20:00 -> Sun 02:00
    assert is_open_at(hours, _dt.datetime(2026, 2, 15, 1, 0)) is True  # Sun 01:00
    assert is_open_at(hours, _dt.datetime(2026, 2, 15, 3, 0)) is False


def test_zero_length_period_means_closed_that_day() -> None:
    # Some sources encode "closed Monday" as 0000-0000 rather than omitting the day.
    hours = [
        {"open": {"day": 1, "time": "0000"}, "close": {"day": 1, "time": "0000"}},  # Mon
        _p(5, "1700", 5, "2300"),  # real Friday hours
    ]
    assert is_open_on(hours, MON) is False
    assert is_open_on(hours, FRI) is True


def test_24_7_venue_has_open_ended_period() -> None:
    hours = [{"open": {"day": 0, "time": "0000"}, "close": None}]
    assert is_open_on(hours, MON) is True
    assert is_open_at(hours, _dt.datetime(2026, 2, 16, 4, 30)) is True


def test_19_00_boundary_is_inclusive_at_open_exclusive_at_close() -> None:
    assert is_open_at([_p(5, "1900", 5, "2300")], _dt.datetime(2026, 2, 13, 19, 0)) is True
    assert is_open_at([_p(5, "1200", 5, "1900")], _dt.datetime(2026, 2, 13, 19, 0)) is False


def test_malformed_entries_are_skipped_not_fatal() -> None:
    hours = [
        {"open": {"day": 5}, "close": {"day": 5, "time": "2300"}},  # missing time
        "garbage",
        _p(5, "1700", 5, "2300"),  # this one is valid
    ]
    assert is_open_on(hours, FRI) is True


@pytest.mark.parametrize("bad", [[{"open": {"day": 9, "time": "1800"}, "close": None}]])
def test_out_of_range_day_is_ignored(bad) -> None:
    # has_known_hours is True (there's an 'open'), but the single period is unparseable,
    # so nothing matches -> closed.
    assert is_open_on(bad, FRI) is False
