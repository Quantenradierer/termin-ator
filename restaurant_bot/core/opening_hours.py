"""Evaluating Google-style opening hours (T21).

``opening_hours_json`` holds a Google-Places-style ``periods`` array::

    [{"open": {"day": 6, "time": "1800"}, "close": {"day": 0, "time": "0200"}}, ...]

* ``day`` is 0-6 with **0 = Sunday** (Google's convention).
* ``time`` is local 24h ``"HHMM"``.
* A period whose ``close`` is missing means "open from then on" -- a 24/7 venue is a single
  such period.
* ``close`` earlier in the week than ``open`` wraps past Sunday midnight (overnight bars).

Missing / empty hours mean *unknown*, and unknown is treated as **open** (Q10): only a
positive "closed at that moment" ever removes a restaurant from a poll.
"""

from __future__ import annotations

import datetime as _dt

_WEEK_MINUTES = 7 * 24 * 60
DINNER_TIME = _dt.time(19, 0)  # the moment /start-poll checks against (Q9)


def _minute_of_week(day: int, hhmm: str) -> int:
    hhmm = hhmm.strip()
    if len(hhmm) == 4 and hhmm.isdigit():
        hours, minutes = int(hhmm[:2]), int(hhmm[2:])
    elif ":" in hhmm:  # tolerate "18:00"
        hours, minutes = (int(part) for part in hhmm.split(":", 1))
    else:
        raise ValueError(f"bad time {hhmm!r}")
    if not (0 <= day <= 6 and 0 <= hours <= 24 and 0 <= minutes < 60):
        raise ValueError(f"out-of-range day/time {day!r} {hhmm!r}")
    return day * 1440 + hours * 60 + minutes


def _google_weekday(date: _dt.date) -> int:
    """Python's Monday=0..Sunday=6 -> Google's Sunday=0..Saturday=6."""
    return date.isoweekday() % 7


def has_known_hours(periods: list[dict] | None) -> bool:
    return bool(periods) and any(isinstance(p, dict) and p.get("open") for p in periods)


def is_open_at(periods: list[dict] | None, when: _dt.datetime) -> bool:
    """Is the restaurant open at ``when`` (interpreted in its local time)? Unknown -> True."""
    if not has_known_hours(periods):
        return True

    query = _google_weekday(when.date()) * 1440 + when.hour * 60 + when.minute
    assert periods is not None
    for period in periods:
        if not isinstance(period, dict):
            continue
        open_spec = period.get("open")
        if not isinstance(open_spec, dict):
            continue
        try:
            start = _minute_of_week(int(open_spec["day"]), str(open_spec["time"]))
        except (KeyError, TypeError, ValueError):
            continue

        close_spec = period.get("close")
        if not isinstance(close_spec, dict):
            return True  # open-ended period == always open (24/7 venue)
        try:
            end = _minute_of_week(int(close_spec["day"]), str(close_spec["time"]))
        except (KeyError, TypeError, ValueError):
            continue
        if end == start:
            continue  # zero-length period -- some sources encode "closed" as 0000-0000
        if end < start:  # overnight / wraps past Sunday midnight
            end += _WEEK_MINUTES

        if start <= query < end or start <= query + _WEEK_MINUTES < end:
            return True
    return False


def is_open_on(
    periods: list[dict] | None,
    date: _dt.date,
    *,
    at_time: _dt.time = DINNER_TIME,
) -> bool:
    """Is the restaurant open on ``date`` at ``at_time`` (default 19:00)? Unknown -> True."""
    return is_open_at(periods, _dt.datetime.combine(date, at_time))
