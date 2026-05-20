"""Real-time trade stream collector (Phase 2).

Subscribes to the Polymarket CLOB websocket ``market`` channel for tracked
tokens, normalizes fills into :class:`~app.schemas.TradeEvent`, persists them to
the ``trades`` hypertable, and fans them out to the signal pipeline (whale,
momentum, smart-wallet detectors).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from app.collectors import BaseCollector
from app.schemas import TradeEvent


class TradeStream(BaseCollector):
    name = "trades"

    async def run(self) -> None:  # pragma: no cover - Phase 2
        raise NotImplementedError("TradeStream is implemented in Phase 2")

    async def stream(self) -> AsyncIterator[TradeEvent]:
        """Yield normalized trade events as they arrive."""
        raise NotImplementedError
        yield  # pragma: no cover - makes this an async generator
