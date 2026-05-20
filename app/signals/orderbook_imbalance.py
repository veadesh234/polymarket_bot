"""Order book imbalance detector (Phase 3).

Compares aggregated bid vs. ask depth within ``orderbook_depth_levels`` of the
mid-price and emits a normalized imbalance score in ``[0, 1]`` with a side.
"""

from __future__ import annotations

from app.config import get_settings
from app.schemas import OrderbookSnapshotData, SignalResult
from app.signals import SignalDetector


class OrderbookImbalanceDetector(SignalDetector):
    signal_name = "orderbook"

    def __init__(self) -> None:
        self.settings = get_settings()

    async def evaluate(  # type: ignore[override]
        self, snapshot: OrderbookSnapshotData
    ) -> SignalResult:
        raise NotImplementedError(
            "OrderbookImbalanceDetector is implemented in Phase 3"
        )
