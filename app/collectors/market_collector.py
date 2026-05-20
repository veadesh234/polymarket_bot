"""Market universe collector (Phase 2).

Polls the Polymarket Gamma API for active markets in the configured categories
(politics, geopolitics, central-bank decisions, court/regulatory outcomes),
upserts them into ``markets``, and exposes the set of token IDs the streaming
collectors should subscribe to.
"""

from __future__ import annotations

from app.collectors import BaseCollector
from app.schemas import MarketData


class MarketCollector(BaseCollector):
    name = "market"

    async def run(self) -> None:  # pragma: no cover - Phase 2
        raise NotImplementedError("MarketCollector is implemented in Phase 2")

    async def fetch_markets(self) -> list[MarketData]:
        """Fetch the active, in-scope market universe from the Gamma API."""
        raise NotImplementedError

    async def tracked_token_ids(self) -> list[str]:
        """Return token IDs the trade/orderbook streams should subscribe to."""
        raise NotImplementedError
