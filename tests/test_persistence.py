from __future__ import annotations

import datetime as _dt

import aiosqlite
import pytest

from restaurant_bot.db import (
    ActivePoll,
    AlreadyExists,
    ArchiveOption,
    Database,
    PendingReminder,
)

NOW = _dt.datetime(2026, 9, 6, 12, 0, tzinfo=_dt.UTC)


async def test_init_idempotent(tmp_path) -> None:
    path = str(tmp_path / "a.db")
    db1 = await Database.connect(path)
    await db1.init()
    await db1.close()
    db2 = await Database.connect(path)  # connect() calls init() again
    await db2.close()


async def test_migration_adds_visit_date(tmp_path) -> None:
    path = str(tmp_path / "old.db")
    # Simulate a v1 database: restaurants table without visit_date, a retired winner,
    # and a matching poll row.
    raw = await aiosqlite.connect(path)
    await raw.executescript(
        "CREATE TABLE schema_version (version INTEGER NOT NULL);"
        "INSERT INTO schema_version (version) VALUES (1);"
        "CREATE TABLE restaurants ("
        " id INTEGER PRIMARY KEY, text TEXT, text_norm TEXT UNIQUE, weight REAL,"
        " active INTEGER, created_at TEXT, retired_at TEXT);"
        "INSERT INTO restaurants VALUES (1, 'Old Winner', 'old winner', 1.4, 0,"
        " '2026-01-01T00:00:00+00:00', '2026-09-13T00:00:00+00:00');"
        "CREATE TABLE polls (id INTEGER PRIMARY KEY, message_id INTEGER, channel_id INTEGER,"
        " dinner_date TEXT, created_at TEXT, closed_at TEXT, status TEXT,"
        " winner_restaurant_id INTEGER, tie_broken INTEGER, tie_break_kind TEXT);"
        "INSERT INTO polls VALUES (1, 1, 1, '2026-09-12', '2026-09-05T00:00:00+00:00',"
        " '2026-09-13T00:00:00+00:00', 'completed', 1, 0, NULL);"
    )
    await raw.commit()
    await raw.close()

    db = await Database.connect(path)
    try:
        retired = await db.list_retired()
        assert len(retired) == 1
        assert retired[0].visit_date == "2026-09-12"  # backfilled from the poll
        # v3 table is present after migration
        async with db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='reminders'"
        ) as cur:
            assert await cur.fetchone() is not None
        # v4 enrichment columns were added by ALTER
        async with db._conn.execute("PRAGMA table_info(restaurants)") as cur:
            cols = {r["name"] for r in await cur.fetchall()}
        assert {"opening_hours_json", "enrichment_status", "enrichment_attempts"} <= cols
        assert retired[0].enrichment is not None
        assert retired[0].enrichment.status == "pending"
        # v5 adds reminders.message_id
        async with db._conn.execute("PRAGMA table_info(reminders)") as cur:
            reminder_cols = {r["name"] for r in await cur.fetchall()}
        assert "message_id" in reminder_cols
        async with db._conn.execute("SELECT version FROM schema_version") as cur:
            assert (await cur.fetchone())["version"] == 5
    finally:
        await db.close()


async def test_reminder_roundtrip(db: Database) -> None:
    r = await db.add_restaurant("Reminder Cafe", now=NOW)
    await db.archive_poll(
        message_id=7,
        channel_id=88,
        dinner_date="2026-10-05",
        created_at=NOW.isoformat(),
        closed_at=NOW.isoformat(),
        status="completed",
        winner_restaurant_id=r.id,
        tie_broken=False,
        tie_break_kind=None,
        options=[ArchiveOption(r.id, r.text, 2, 1.0, 1.2)],
        new_weights={r.id: 1.2},
        deactivate_restaurant_id=r.id,
        reminder=PendingReminder(
            channel_id=88,
            restaurant_text=r.text,
            visit_date="2026-10-05",
            remind_at="2026-10-05T07:00:00+00:00",
            message_id=999,
            created_at=NOW.isoformat(),
        ),
    )
    pending = await db.pending_reminders()
    assert len(pending) == 1
    assert pending[0].message_id == 999
    assert pending[0].channel_id == 88

    await db.mark_reminder_sent(pending[0].id)
    assert await db.pending_reminders() == []
    assert (await db.get_reminder(pending[0].id)).sent is True


async def test_add_and_duplicate(db: Database) -> None:
    r = await db.add_restaurant("Pizza Palace", now=NOW)
    assert r.weight == 1.0
    assert r.active is True
    with pytest.raises(AlreadyExists):
        await db.add_restaurant("  pizza   palace ", now=NOW)


async def test_duplicate_against_retired(db: Database) -> None:
    r = await db.add_restaurant("Sushi Go", now=NOW)
    await _retire(db, r.id)
    with pytest.raises(AlreadyExists):
        await db.add_restaurant("sushi go", now=NOW)


async def test_list_ordering(db: Database) -> None:
    a = await db.add_restaurant("Alpha", now=NOW)
    b = await db.add_restaurant("Bravo", now=NOW)
    await db.archive_poll(
        message_id=1,
        channel_id=1,
        dinner_date="2026-09-12",
        created_at=NOW.isoformat(),
        closed_at=NOW.isoformat(),
        status="completed",
        winner_restaurant_id=None,
        tie_broken=False,
        tie_break_kind=None,
        options=[],
        new_weights={a.id: 2.0, b.id: 0.5},
        deactivate_restaurant_id=None,
    )
    active = await db.list_active()
    assert [r.text for r in active] == ["Alpha", "Bravo"]  # weight desc


async def test_archive_poll_atomic_rollback(db: Database, monkeypatch) -> None:
    r = await db.add_restaurant("Rollback Cafe", now=NOW)

    real_executemany = db._conn.executemany

    async def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(db._conn, "executemany", boom)
    with pytest.raises(RuntimeError):
        await db.archive_poll(
            message_id=1,
            channel_id=1,
            dinner_date="2026-09-12",
            created_at=NOW.isoformat(),
            closed_at=NOW.isoformat(),
            status="completed",
            winner_restaurant_id=r.id,
            tie_broken=False,
            tie_break_kind=None,
            options=[ArchiveOption(r.id, r.text, 3, 1.0, 1.3)],
            new_weights={r.id: 1.3},
            deactivate_restaurant_id=r.id,
        )
    monkeypatch.setattr(db._conn, "executemany", real_executemany)

    after = await db.get_restaurant(r.id)
    assert after.weight == 1.0
    assert after.active is True
    async with db._conn.execute("SELECT COUNT(*) AS n FROM polls") as cur:
        assert (await cur.fetchone())["n"] == 0


async def test_active_poll_roundtrip_and_clear(db: Database) -> None:
    a = await db.add_restaurant("A", now=NOW)
    b = await db.add_restaurant("B", now=NOW)
    poll = ActivePoll(
        message_id=111,
        channel_id=222,
        dinner_date="2026-09-12",
        duration_h=168,
        created_at=NOW.isoformat(),
        expires_at=(NOW + _dt.timedelta(hours=168)).isoformat(),
    )
    await db.set_active_poll(poll, [(1, a.id), (2, b.id)])
    got = await db.get_active_poll()
    assert got is not None and got.message_id == 111
    assert await db.get_active_poll_options() == {1: a.id, 2: b.id}
    await db.clear_active_poll()
    assert await db.get_active_poll() is None


async def test_hard_delete_keeps_archive(db: Database) -> None:
    r = await db.add_restaurant("Typo Diner", now=NOW)
    await db.archive_poll(
        message_id=9,
        channel_id=9,
        dinner_date="2026-09-12",
        created_at=NOW.isoformat(),
        closed_at=NOW.isoformat(),
        status="completed",
        winner_restaurant_id=r.id,
        tie_broken=False,
        tie_break_kind=None,
        options=[ArchiveOption(r.id, r.text, 4, 1.0, 1.4)],
        new_weights={r.id: 1.4},
        deactivate_restaurant_id=r.id,
    )
    await db.hard_delete(r.id)
    async with db._conn.execute("SELECT restaurant_text, restaurant_id FROM poll_options") as cur:
        row = await cur.fetchone()
    assert row["restaurant_text"] == "Typo Diner"
    assert row["restaurant_id"] is None  # FK set null, archive text preserved


async def test_retire_sets_visit_date_and_reactivate_clears_it(db: Database) -> None:
    r = await db.add_restaurant("Return Later", now=NOW)
    await db.archive_poll(
        message_id=1,
        channel_id=1,
        dinner_date="2026-10-03",
        created_at=NOW.isoformat(),
        closed_at=NOW.isoformat(),
        status="completed",
        winner_restaurant_id=r.id,
        tie_broken=False,
        tie_break_kind=None,
        options=[ArchiveOption(r.id, r.text, 3, 1.0, 1.3)],
        new_weights={r.id: 1.3},
        deactivate_restaurant_id=r.id,
    )
    retired = await db.get_restaurant(r.id)
    assert retired.active is False
    assert retired.visit_date == "2026-10-03"
    assert (await db.list_retired())[0].id == r.id

    await db.reactivate(r.id)
    back = await db.get_restaurant(r.id)
    assert back.active is True
    assert back.retired_at is None
    assert back.visit_date is None
    assert back.weight == 1.0
    assert await db.list_retired() == []
    assert [x.id for x in await db.list_active()] == [r.id]


async def _retire(db: Database, restaurant_id: int) -> None:
    await db.archive_poll(
        message_id=1,
        channel_id=1,
        dinner_date="2026-09-12",
        created_at=NOW.isoformat(),
        closed_at=NOW.isoformat(),
        status="completed",
        winner_restaurant_id=restaurant_id,
        tie_broken=False,
        tie_break_kind=None,
        options=[],
        new_weights={},
        deactivate_restaurant_id=restaurant_id,
    )
