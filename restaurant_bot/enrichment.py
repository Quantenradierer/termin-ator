"""Restaurant enrichment via the OpenAI Responses API + web search (T20).

Given whatever the user typed into ``/add-restaurant`` (a name, a URL, a Maps link), ask a
model with the built-in ``web_search`` tool to identify the place and return structured
facts: canonical name, address / area, food category, a Google-style weekly opening-hours
schedule, rating, and a "permanently closed" flag.

The call is wrapped by :class:`EnrichmentWorker` (``enrichment_worker.py``); anything that
goes wrong here raises and is turned into a ``failed`` attempt there.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging

from openai import AsyncOpenAI

from .db import ENRICHMENT_OK, RestaurantEnrichment

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_S = 90.0

_INSTRUCTIONS = """\
You identify restaurants for a dinner-planning bot.

You are given whatever a user typed: a restaurant name, a website URL, or a Google Maps
link. Use web search to find that specific restaurant. Assume it is in or near {city}
unless the input (a URL, an address, an explicit city) clearly points somewhere else.

Return the structured object. Rules:
- If you cannot confidently identify one specific real restaurant, set "identified" to
  false and leave every other field null / empty.
- "opening_hours" is the regular weekly schedule as an array of Google-style periods:
  {{"open": {{"day": D, "time": "HHMM"}}, "close": {{"day": D, "time": "HHMM"}}}} where
  day 0 = Sunday ... 6 = Saturday and time is local 24-hour "HHMM". A period that runs past
  midnight has a "close" on the next day. A 24/7 venue is a single period with "close" null.
  If you cannot find opening hours, use an empty array.
- "category" and "description" must be written in German. "category" is a short phrase such
  as "Italienisch · Pizza" or "Vietnamesische Küche". "description" is one short sentence.
- "rating" is the Google Maps rating from 0 to 5 if available, else null.
- "area" is the neighbourhood / district (e.g. "Sternschanze"), not the city.
- "permanently_closed" is true only if sources say the restaurant has closed for good.
"""

_TIME_PROPS = {
    "type": "object",
    "properties": {
        "day": {"type": "integer"},
        "time": {"type": "string"},
    },
    "required": ["day", "time"],
    "additionalProperties": False,
}

_SCHEMA = {
    "type": "object",
    "properties": {
        "identified": {"type": "boolean"},
        "canonical_name": {"type": ["string", "null"]},
        "address": {"type": ["string", "null"]},
        "city": {"type": ["string", "null"]},
        "country": {"type": ["string", "null"]},
        "area": {"type": ["string", "null"]},
        "latitude": {"type": ["number", "null"]},
        "longitude": {"type": ["number", "null"]},
        "category": {"type": ["string", "null"]},
        "opening_hours": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "open": _TIME_PROPS,
                    "close": {
                        "anyOf": [
                            _TIME_PROPS,
                            {"type": "null"},
                        ]
                    },
                },
                "required": ["open", "close"],
                "additionalProperties": False,
            },
        },
        "website_url": {"type": ["string", "null"]},
        "booking_url": {"type": ["string", "null"]},
        "phone": {"type": ["string", "null"]},
        "price_range": {"type": ["string", "null"]},
        "rating": {"type": ["number", "null"]},
        "description": {"type": ["string", "null"]},
        "source_url": {"type": ["string", "null"]},
        "permanently_closed": {"type": "boolean"},
    },
    "required": [
        "identified",
        "canonical_name",
        "address",
        "city",
        "country",
        "area",
        "latitude",
        "longitude",
        "category",
        "opening_hours",
        "website_url",
        "booking_url",
        "phone",
        "price_range",
        "rating",
        "description",
        "source_url",
        "permanently_closed",
    ],
    "additionalProperties": False,
}


def _clean_periods(raw: object) -> list[dict] | None:
    """Keep only well-formed ``{"open": {...}, "close": {...}|None}`` entries."""
    if not isinstance(raw, list):
        return None
    periods: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        open_spec = entry.get("open")
        if not (isinstance(open_spec, dict) and "day" in open_spec and "time" in open_spec):
            continue
        period: dict = {"open": {"day": int(open_spec["day"]), "time": str(open_spec["time"])}}
        close_spec = entry.get("close")
        if isinstance(close_spec, dict) and "day" in close_spec and "time" in close_spec:
            period["close"] = {"day": int(close_spec["day"]), "time": str(close_spec["time"])}
        else:
            period["close"] = None
        periods.append(period)
    return periods or None


def _payload_to_meta(data: dict) -> RestaurantEnrichment:
    if not data.get("identified"):
        return RestaurantEnrichment(status=ENRICHMENT_OK, attempts=0)

    rating = data.get("rating")
    try:
        rating = float(rating) if rating is not None else None
    except (TypeError, ValueError):
        rating = None

    def _coord(key: str) -> float | None:
        value = data.get(key)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    return RestaurantEnrichment(
        status=ENRICHMENT_OK,
        attempts=0,
        canonical_name=data.get("canonical_name") or None,
        address=data.get("address") or None,
        city=data.get("city") or None,
        country=data.get("country") or None,
        area=data.get("area") or None,
        latitude=_coord("latitude"),
        longitude=_coord("longitude"),
        category=data.get("category") or None,
        opening_hours=_clean_periods(data.get("opening_hours")),
        website_url=data.get("website_url") or None,
        booking_url=data.get("booking_url") or None,
        phone=data.get("phone") or None,
        price_range=data.get("price_range") or None,
        rating=rating,
        description=data.get("description") or None,
        source_url=data.get("source_url") or None,
        permanently_closed=bool(data.get("permanently_closed")),
    )


class Enricher:
    """Thin wrapper around one OpenAI client + model + city hint."""

    def __init__(self, *, api_key: str, model: str, city: str) -> None:
        self._client = AsyncOpenAI(api_key=api_key, timeout=REQUEST_TIMEOUT_S)
        self._model = model
        self._city = city

    async def aclose(self) -> None:
        await self._client.close()

    async def lookup(self, query: str) -> tuple[RestaurantEnrichment, str]:
        """Return ``(metadata, raw_json_string)``. Raises on API / parse failure."""
        response = await self._client.responses.create(
            model=self._model,
            instructions=_INSTRUCTIONS.format(city=self._city),
            input=f"Restaurant to identify: {query}",
            tools=[{"type": "web_search"}],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "restaurant_facts",
                    "schema": _SCHEMA,
                    "strict": True,
                }
            },
        )
        raw = (response.output_text or "").strip()
        if not raw:
            raise ValueError("empty response from model")
        data = json.loads(raw)
        return _payload_to_meta(data), raw


def utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)
