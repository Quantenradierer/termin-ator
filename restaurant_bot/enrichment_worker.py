"""Background restaurant-enrichment worker (T20).

Same shape as :class:`restaurant_bot.lifecycle.PollScheduler`: a DB-backed status column
(``enrichment_status``), an ``asyncio`` task per unit of work, a ``reconcile()`` on startup
and a slow safety-net loop so nothing is lost across restarts.

``/add-restaurant`` inserts a row with ``enrichment_status = 'pending'`` and calls
:meth:`EnrichmentWorker.enqueue`. Rows are processed **one at a time** under a single lock
(Q19); a lookup that raises becomes a ``failed`` attempt and is retried on later passes up
to :data:`~restaurant_bot.config.MAX_ENRICHMENT_ATTEMPTS` times (Q8). The worker never posts
to Discord -- enriched data just shows up in ``/list-restaurants`` (Q15).
"""

from __future__ import annotations

import asyncio
import logging

from .config import MAX_ENRICHMENT_ATTEMPTS, Config
from .db import ENRICHMENT_OK, Database
from .enrichment import Enricher, utcnow

log = logging.getLogger(__name__)

_SAFETY_NET_INTERVAL_S = 15 * 60


class EnrichmentWorker:
    def __init__(self, db: Database, config: Config, *, enricher: Enricher | None = None) -> None:
        self._db = db
        self._config = config
        self._enricher = enricher or Enricher(
            api_key=config.openai_api_key,
            model=config.openai_model,
            city=config.restaurant_city,
        )
        self._lock = asyncio.Lock()
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._safety_task: asyncio.Task[None] | None = None
        self._reconciling = False

    # -- public API -------------------------------------------------
    def enqueue(self, restaurant_id: int) -> None:
        """Best-effort immediate enrichment of one freshly added restaurant."""
        if restaurant_id in self._tasks and not self._tasks[restaurant_id].done():
            return
        self._tasks[restaurant_id] = asyncio.create_task(self._run_one(restaurant_id))

    async def reconcile(self) -> None:
        """Enrich every row still owed a lookup -- covers adds made while the bot was down.

        Re-entrant-safe: ``on_ready`` can fire more than once, but only one sweep runs.
        """
        if self._reconciling:
            return
        self._reconciling = True
        try:
            for restaurant in await self._db.list_pending_enrichment(
                max_attempts=MAX_ENRICHMENT_ATTEMPTS
            ):
                await self._process(restaurant.id)
        finally:
            self._reconciling = False

    def start_safety_net(self) -> None:
        if self._safety_task is None or self._safety_task.done():
            self._safety_task = asyncio.create_task(self._safety_net_loop())

    async def shutdown(self) -> None:
        for task in (self._safety_task, *self._tasks.values()):
            if task is not None and not task.done():
                task.cancel()
        self._tasks.clear()
        await self._enricher.aclose()

    # -- internals ------------------------------------------------
    async def _run_one(self, restaurant_id: int) -> None:
        try:
            await self._process(restaurant_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("enrichment task for restaurant %s crashed", restaurant_id)
        finally:
            self._tasks.pop(restaurant_id, None)

    async def _process(self, restaurant_id: int) -> None:
        async with self._lock:
            try:
                restaurant = await self._db.get_restaurant(restaurant_id)
            except KeyError:
                return
            meta = restaurant.enrichment
            if meta is None or meta.status == ENRICHMENT_OK:
                return
            if meta.attempts >= MAX_ENRICHMENT_ATTEMPTS:
                return

            query = restaurant.text
            try:
                result, raw = await self._enricher.lookup(query)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "enrichment failed for %r (attempt %s): %s",
                    query,
                    meta.attempts + 1,
                    exc,
                )
                await self._db.mark_enrichment_failed(restaurant_id)
                return

            await self._db.apply_enrichment(restaurant_id, result, now=utcnow(), raw_response=raw)
            log.info("enriched %r -> %s", query, result.canonical_name or "(not identified)")

    async def _safety_net_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(_SAFETY_NET_INTERVAL_S)
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("enrichment safety-net iteration failed")
