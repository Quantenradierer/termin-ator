# T20 — Restaurant enrichment via OpenAI web search

**Depends on:** T02, T04, T05, T10
**Traces to:** restaurant-enrichment design interview (referenced below as `EQ1`–`EQ26`)

## Context
When someone runs `/add-restaurant` (a name, a URL, a Maps link), a background worker asks
an OpenAI model with the built-in `web_search` tool to identify the place and collect
structured facts: canonical name, address / area, food category, a machine-checkable weekly
opening-hours schedule, rating, and a "permanently closed" flag. The data is stored on the
`restaurants` row and shown by `/list-restaurants` (T21); code can later ask "is this place
open on date X" (T21).

The lookup is **not** on the interaction's critical path (`EQ6`): `/add-restaurant` replies
immediately and the columns fill in later. Nothing is posted to Discord by the worker
(`EQ15`).

## Requirements

### Config (`config.py`)
- `OPENAI_API_KEY` — **required**, `ConfigError` at startup if missing (`EQ3`).
- `OPENAI_MODEL` — optional, default `gpt-4.1`.
- `RESTAURANT_CITY` — **required** (e.g. `Hamburg, Germany`); fed to the prompt and the
  `web_search` `user_location` so bare names resolve locally (`EQ22`).
- `MAX_ENRICHMENT_ATTEMPTS = 3` — non-env constant (`EQ8`).

### Schema (`db.py`) — `SCHEMA_VERSION = 4`
- Nullable columns on `restaurants` (`EQ4`): `canonical_name`, `address`, `city`, `country`,
  `area`, `latitude`, `longitude`, `category`, `opening_hours_json`, `website_url`,
  `booking_url`, `phone`, `price_range`, `rating`, `description`, `source_url`,
  `permanently_closed` (INTEGER 0/1), `raw_response`, `enriched_at`,
  `enrichment_status` (`pending` | `ok` | `failed`, default `pending`),
  `enrichment_attempts` (INTEGER default 0).
- Fresh DBs get the columns from `_SCHEMA`; existing DBs get `ALTER TABLE … ADD COLUMN`
  in `_migrate`, guarded by `PRAGMA table_info` (same pattern as the v2 `visit_date`
  migration).
- `opening_hours_json`: a Google-Places-style `periods` array (`EQ5`) — see T21.
- New data-access methods: `list_pending_enrichment(max_attempts)`,
  `mark_enrichment_failed(id)` (bumps `enrichment_attempts`),
  `apply_enrichment(id, meta, *, now, raw_response)` (writes the columns, sets
  `enrichment_status='ok'`, and retires the row — `active=0`, `retired_at=now`, no
  `visit_date` — when `permanently_closed`, with no special handling for a live poll:
  `EQ13`/`EQ24`).
- `reactivate(id)` also resets `enrichment_status='pending'`, `enrichment_attempts=0`,
  `permanently_closed=0` so the row is re-enriched (`EQ23`).

### Enrichment call (`enrichment.py`)
- Official `openai` async SDK, Responses API, `tools=[{"type": "web_search"}]`, Structured
  Outputs (`text.format` = strict `json_schema`) (`EQ3`).
- `category` and `description` come back in **German**; addresses as-is (`EQ16`).
- A clean response that could not identify the place → `identified: false`, all fields
  null, still `enrichment_status='ok'`, **no retry** (`EQ25`).

### Worker (`enrichment_worker.py`) — mirrors `PollScheduler`
- `/add-restaurant` inserts the row (`enrichment_status='pending'`) and calls
  `EnrichmentWorker.enqueue(id)` → best-effort `asyncio` task (`EQ6`, `EQ19`).
- `reconcile()` on `on_ready` and a 15-minute safety-net loop sweep
  `list_pending_enrichment` — covers adds made while the bot was down (`EQ7`). Reconcile is
  re-entrant-safe (`on_ready` can fire repeatedly).
- Rows processed **one at a time** under a single lock (`EQ19`).
- On any exception/timeout → `mark_enrichment_failed`; retried on later passes until
  `enrichment_attempts` reaches `MAX_ENRICHMENT_ATTEMPTS`, then left `failed` (`EQ8`).
- Never sends a Discord message (`EQ15`).

### `/add-restaurant` (`commands/add.py`)
- Reply text unchanged (`EQ26`); dedup still on the raw typed string.

## Acceptance criteria
- Missing `OPENAI_API_KEY` or `RESTAURANT_CITY` → `ConfigError` at startup.
- A v1/v3 database opens, migrates to v4, and gains the enrichment columns; existing rows
  read back with `enrichment.status == "pending"`.
- `apply_enrichment` with `permanently_closed=True` retires the row (gone from
  `list_active`, present in `list_retired` with `visit_date is None`).
- A lookup that raises is retried exactly 3 times across reconcile passes, then the row
  stops appearing in `list_pending_enrichment`.
- `identified: false` → row ends `ok` with `enrichment_attempts == 0`.
- `reactivate` puts a row back into `list_pending_enrichment`.
