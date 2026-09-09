# T21 — "Is it open on the dinner date" + enriched list display

**Depends on:** T13, T20
**Traces to:** restaurant-enrichment design interview (`EQ1`, `EQ5`, `EQ9`–`EQ13`, `EQ17`)

## Context
The consumer side of T20. Turns the stored opening hours into a machine check and wires it
into `/start-poll`, and surfaces the useful enrichment facts in `/list-restaurants`.

## Opening-hours format (`opening_hours_json`, `EQ5`)
A Google-Places-style `periods` array:

```json
[{"open": {"day": 6, "time": "1800"}, "close": {"day": 0, "time": "0200"}}, ...]
```

- `day` 0-6, **0 = Sunday** … 6 = Saturday.
- `time` local 24h `"HHMM"`.
- `close` missing / `null` → open-ended (a 24/7 venue is one such period).
- `close` earlier in the week than `open` → wraps past Sunday midnight (overnight bars).
- `open == close` → zero-length → that day is treated as **closed** (some sources encode a
  closed day as `0000-0000`).
- Whole array empty / `null` → hours **unknown**.

## Requirements

### `core/opening_hours.py`
- `is_open_at(periods, datetime) -> bool` and
  `is_open_on(periods, date, *, at_time=19:00) -> bool`.
- Unknown hours → **`True`** (`EQ10`): only a positive "closed at that moment" is ever
  `False`.
- Malformed period entries are skipped, never fatal.

### `/start-poll` (`commands/poll.py`, `EQ9`)
- Before sampling, drop every active restaurant that is **not** `is_open_on(hours, dinner)`
  at 19:00, evaluated in the bot's configured `TZ` (`EQ11`) — silently, no message.
- Also drop restaurants with `permanently_closed = 1` (`EQ13`).
- The existing `MIN_ACTIVE_TO_START_POLL` check runs against the **filtered** pool, so a
  poll always has ≥ 2 real options; if the filter leaves fewer, the user gets the existing
  "not enough restaurants" reply.

### `/list-restaurants` (`commands/list_cmd.py`, `strings_de.list_active_line`, `EQ17`)
- Each active line appends, when present: the `canonical_name` (only if it differs from the
  typed text, case-insensitively), `category`, `area` (neighbourhood, **not** city),
  and `★ <rating>` (one decimal, German comma). Joined with ` · `.
- `pending` / `failed` / not-yet-enriched rows render exactly as before.
- Retired display is unchanged: a restaurant auto-retired as permanently closed shows in
  "Bereits besucht" with a `?` date, like any dateless retired row (`EQ14`).

## Acceptance criteria
- `is_open_on(None, any_date)` and `is_open_on([], any_date)` are `True`.
- A Fri-17:00–23:00 period → open on that Friday at 19:00, closed the next day.
- Overnight period `Sat 20:00 → Sun 02:00` → open Sun 01:00, closed Sun 03:00.
- `0000-0000` for a day → closed that day.
- `/start-poll` candidate pool excludes a restaurant closed at 19:00 on the dinner date and
  one with `permanently_closed = 1`; keeps ones with unknown hours.
- A `/list-restaurants` line for an enriched restaurant shows category / area / rating; an
  unenriched one shows just `name — weight`.
