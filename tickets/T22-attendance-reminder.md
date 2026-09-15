# T22 — Attendance question on the winner announcement, reminder pings reactors only

**Depends on:** T14, T15, T19
**Traces to:** user request (post-design)

## Context
T19 pinged everyone who voted in the poll (any option) as the visit-day reminder audience.
That over-notifies (someone who voted for a restaurant that *didn't* win may not actually be
coming) and gives no headcount for a reservation. Replace it: ask for attendance directly
on the winner announcement, and ping whoever reacted to *that* message.

## Requirements
- The winner announcement (`strings_de.poll_winner`) gains a second line in the **same**
  message: "Wer ist alles dabei? Reagiert mit einem Emoji auf diese Nachricht, damit wir
  wissen, für wie viele wir reservieren müssen."
- `close_poll` (T14) sends that message *before* archiving (not after, as previously), so the
  sent message's id can be stored on the reminder row. Best-effort: if sending fails or the
  channel can't be resolved, the reminder is still created with `message_id = NULL`.
- `reminders.message_id` (schema v5, additive `ALTER TABLE`) replaces `voter_ids` as the
  source of who gets pinged. `voter_ids` stays in the schema for old rows but is no longer
  populated (`archive_poll` always writes `'[]'`); poll-close no longer walks
  `PollAnswer.voters()` at all.
- At reminder-fire time (T15, `PollScheduler._fire_reminder`), attendance is read **live**:
  `fetch_message(message_id)` → every `Reaction.users()` across all emoji, de-duplicated,
  excluding bot users. This intentionally happens at fire time (not poll-close time) so a
  reaction added any time before the reminder fires still counts. A `message_id` of `NULL`
  (announcement never sent) pings nobody rather than failing.
- No new Discord intents needed -- reaction users are read via the REST fetch, not the
  gateway `on_reaction_add` event.

## Acceptance criteria
- Closing a poll with a winner sends one message containing both the winner line and the
  attendance question, and creates one reminder row pointing at that message's id.
- Reacting to the announcement (with any emoji, any time before the reminder fires) adds
  that user to the reminder's mentions; reacting twice with different emoji still mentions
  them once; the bot's own reactions (if any) are never mentioned.
- A reminder whose announcement has zero reactions still fires, with the restaurant name and
  no mentions.
- If the announcement couldn't be sent, the reminder is still created (`message_id = NULL`)
  and later fires with no mentions instead of being silently dropped.
- An old (pre-v5) DB migrates cleanly: `reminders.message_id` is added by `ALTER TABLE`,
  existing unsent rows keep firing (with no mentions, since they have no `message_id`).
