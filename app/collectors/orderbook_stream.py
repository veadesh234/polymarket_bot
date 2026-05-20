"""Order book snapshot collector (Phase 2).

Maintains a live L2 book per tracked token (via the CLOB websocket ``book`` /
``price_change`` events), and periodically writes derived snapshots
(:class:`~app.schemas.OrderbookSnapshotData`) into the
``orderbook_snapshots`` hypertable for the imbalance and micro-price signals.
"""

from __future__ import annotations

from app.collectors import BaseCollector
from app.schemas import OrderbookSnapshotData


class OrderbookStream(BaseCollector):
    name = "orderbook"

    async def run(self) -> None:  # pragma: no cover - Phase 2
        raise NotImplementedError("OrderbookStream is implemented in Phase 2")

    async def snapshot(self, token_id: str) -> OrderbookSnapshotData:
        """Return the current derived snapshot for ``token_id``."""
        raise NotImplementedError
