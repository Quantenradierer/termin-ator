"""``/start-poll`` (T13)."""

from __future__ import annotations

import datetime as _dt
import logging
import random

import discord
from discord import app_commands

from .. import strings_de
from ..config import (
    DEFAULT_POLL_DURATION_HOURS,
    MAX_POLL_DURATION_HOURS,
    MAX_POLL_OPTIONS,
    MIN_ACTIVE_TO_START_POLL,
    MIN_POLL_DURATION_HOURS,
)
from ..core.dates import BadDateFormat, DateInPast, parse_dinner_date
from ..core.opening_hours import is_open_on
from ..core.poll_close import archive_discarded
from ..core.sampling import weighted_sample_without_replacement
from ..db import ActivePoll, Restaurant
from ..deps import Deps

log = logging.getLogger(__name__)


def _open_on(restaurant: Restaurant, dinner: _dt.date) -> bool:
    """Drop restaurants known to be shut at 19:00 on the dinner date, or permanently closed
    (Q9/Q13). Unknown hours count as open (Q10)."""
    meta = restaurant.enrichment
    if meta is not None and meta.permanently_closed:
        return False
    hours = meta.opening_hours if meta is not None else None
    return is_open_on(hours, dinner)


def _select(
    restaurants: list[Restaurant], rng: random.Random, limit: int = MAX_POLL_OPTIONS
) -> list[Restaurant]:
    if len(restaurants) > limit:
        weights = [r.weight for r in restaurants]
        return weighted_sample_without_replacement(restaurants, weights, limit, rng=rng)
    chosen = list(restaurants)
    rng.shuffle(chosen)
    return chosen


_SEP = ";"


async def _restaurant_autocomplete(
    interaction: discord.Interaction, current: str, deps: Deps
) -> list[app_commands.Choice[str]]:
    """Complete the last ``;``-separated segment, keeping the already typed ones."""
    head, _, last = current.rpartition(_SEP)
    typed = {t.strip().casefold() for t in head.split(_SEP) if t.strip()}
    prefix = f"{head.strip()}{_SEP} " if head.strip() else ""
    needle = last.strip().casefold()
    choices: list[app_commands.Choice[str]] = []
    for r in await deps.db.list_active():
        if needle in r.text.casefold() and r.text.casefold() not in typed:
            value = prefix + r.text
            if len(value) <= 100:
                choices.append(app_commands.Choice(name=value[:100], value=value))
        if len(choices) >= 25:
            break
    return choices


async def _discard_existing(interaction: discord.Interaction, deps: Deps) -> bool:
    existing = await deps.db.get_active_poll()
    if existing is None:
        return False

    deps.scheduler.cancel()
    try:
        channel = interaction.client.get_channel(
            existing.channel_id
        ) or await interaction.client.fetch_channel(existing.channel_id)
        message = await channel.fetch_message(existing.message_id)
        if message.poll is not None and not message.poll.is_finalised():
            await message.poll.end()
    except Exception:
        log.exception("failed to end discarded poll message %s", existing.message_id)

    await archive_discarded(deps.db)
    return True


def setup(tree: app_commands.CommandTree, deps: Deps) -> None:
    async def _ac(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await _restaurant_autocomplete(interaction, current, deps)

    @tree.command(
        name="start-poll",
        description="Eine Restaurant-Umfrage für ein Datum starten.",
    )
    @app_commands.describe(
        date="Datum, z. B. 12.09.2026, 12.09. oder 2026-09-12",
        duration_hours=f"Laufzeit in Stunden (Standard {DEFAULT_POLL_DURATION_HOURS} = 7 Tage)",
        restaurants="Optional: Restaurants, die auf jeden Fall dabei sein sollen (mit ; getrennt)",
    )
    @app_commands.autocomplete(restaurants=_ac)
    async def start_poll(
        interaction: discord.Interaction,
        date: str,
        duration_hours: int | None = None,
        restaurants: str | None = None,
    ) -> None:
        today = _dt.datetime.now(deps.config.tz).date()
        try:
            dinner = parse_dinner_date(date, today=today)
        except DateInPast:
            await interaction.response.send_message(strings_de.poll_date_in_past(), ephemeral=True)
            return
        except BadDateFormat:
            await interaction.response.send_message(strings_de.poll_bad_date(), ephemeral=True)
            return

        duration = duration_hours or DEFAULT_POLL_DURATION_HOURS
        duration = max(MIN_POLL_DURATION_HOURS, min(MAX_POLL_DURATION_HOURS, duration))

        forced: list[Restaurant] = []
        if restaurants:
            for name in (t.strip() for t in restaurants.split(_SEP)):
                if not name:
                    continue
                found = await deps.db.find_by_norm(name)
                if found is None or not found.active:
                    await interaction.response.send_message(
                        strings_de.poll_unknown_restaurant(name), ephemeral=True
                    )
                    return
                if found.id not in {r.id for r in forced}:
                    forced.append(found)
            if len(forced) > MAX_POLL_OPTIONS:
                await interaction.response.send_message(
                    strings_de.poll_too_many_chosen(MAX_POLL_OPTIONS), ephemeral=True
                )
                return

        active_restaurants = await deps.db.list_active()
        # Silently drop restaurants that are closed at 19:00 on the dinner date (Q9).
        open_restaurants = [r for r in active_restaurants if _open_on(r, dinner)]
        if len(open_restaurants) < MIN_ACTIVE_TO_START_POLL:
            await interaction.response.send_message(
                strings_de.poll_not_enough_restaurants(MIN_ACTIVE_TO_START_POLL),
                ephemeral=True,
            )
            return
        forced_ids = {r.id for r in forced}
        active_restaurants = [r for r in open_restaurants if r.id not in forced_ids]

        await interaction.response.defer(ephemeral=True)

        discarded = await _discard_existing(interaction, deps)

        rng = random.Random()
        # Explicitly chosen restaurants are always in (even if closed that day); the
        # remaining slots are filled by the usual weighted draw.
        chosen = list(forced)
        slots = MAX_POLL_OPTIONS - len(forced)
        chosen += _select(active_restaurants, rng, slots)
        rng.shuffle(chosen)
        date_label = strings_de.format_date_de(dinner)

        poll_obj = discord.Poll(
            question=strings_de.poll_question(date_label),
            duration=_dt.timedelta(hours=duration),
            multiple=True,
        )
        for restaurant in chosen:
            poll_obj.add_answer(text=restaurant.text)

        channel = interaction.channel
        poll_message = await channel.send(poll=poll_obj)

        sent_answers = poll_message.poll.answers
        options = [(sent_answers[i].id, chosen[i].id) for i in range(len(chosen))]

        now = _dt.datetime.now(_dt.UTC)
        expires_at = poll_message.poll.expires_at or (now + _dt.timedelta(hours=duration))
        await deps.db.set_active_poll(
            ActivePoll(
                message_id=poll_message.id,
                channel_id=channel.id,
                dinner_date=dinner.isoformat(),
                duration_h=duration,
                created_at=now.isoformat(),
                expires_at=expires_at.isoformat(),
            ),
            options,
        )

        companion = [strings_de.poll_companion_header(date_label)]
        for i, restaurant in enumerate(chosen, start=1):
            companion.append(strings_de.poll_companion_line(i, restaurant.text))
        await channel.send("\n".join(companion), suppress_embeds=True)

        deps.scheduler.schedule(expires_at)

        reply = strings_de.poll_started(date_label)
        if discarded:
            reply = f"{strings_de.poll_previous_discarded()}\n{reply}"
        await interaction.followup.send(reply, ephemeral=True)
