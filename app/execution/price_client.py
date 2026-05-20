"""Live CLOB price client.

Thin async wrapper over the Polymarket CLOB price endpoints, used by the
stale-quote guard (Phase 5) and the executor (Phase 6):

* ``GET /midpoint?token_id=...`` -> ``{"mid": "0.52"}``
* ``GET /price?token_id=...&side=buy`` -> ``{"price": "0.53"}``

The JSON-parsing helpers are pure and unit-tested; the network methods reuse the
shared retrying ``fetch_json``.
"""

from __future__ import annotations

from typing import Any

import aiohttp

from app.collectors import fetch_json
from app.config import get_settings
from app.logger import get_logger
from app.models import Side

log = get_logger("price_client")


def parse_midpoint(payload: dict[str, Any]) -> float | None:
    raw = payload.get("mid", payload.get("midpoint"))
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def parse_price(payload: dict[str, Any]) -> float | None:
    raw = payload.get("price")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


class PriceClient:
    def __init__(self) -> None:
        self.settings = get_settings()

    async def get_midpoint(self, token_id: str) -> float | None:
        url = f"{self.settings.clob_api_url}/midpoint"
        async with aiohttp.ClientSession() as session:
            try:
                data = await fetch_json(session, url, params={"token_id": token_id})
            except Exception as exc:  # noqa: BLE001
                log.warning("midpoint fetch failed for {}: {}", token_id, exc)
                return None
        return parse_midpoint(data)

    async def get_price(self, token_id: str, side: Side) -> float | None:
        """Live executable price for ``side`` (BUY -> ask, SELL -> bid)."""
        url = f"{self.settings.clob_api_url}/price"
        params = {"token_id": token_id, "side": side.value.lower()}
        async with aiohttp.ClientSession() as session:
            try:
                data = await fetch_json(session, url, params=params)
            except Exception as exc:  # noqa: BLE001
                log.warning("price fetch failed for {}: {}", token_id, exc)
                return None
        return parse_price(data)

    async def live_price(self, token_id: str, side: Side | None) -> float | None:
        """Side-specific price when a side is known, else the midpoint."""
        if side is not None:
            price = await self.get_price(token_id, side)
            if price is not None:
                return price
        return await self.get_midpoint(token_id)
