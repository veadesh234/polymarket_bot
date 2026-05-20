"""Order book imbalance detector.

Reads the depth imbalance already computed on an
:class:`~app.schemas.OrderbookSnapshotData` —
``(bid_depth - ask_depth) / (bid_depth + ask_depth)`` over the top N levels — and
turns it into a directional score. Bid-heavy books (positive imbalance) imply
upward pressure (BUY); ask-heavy books imply downward pressure (SELL).

Confidence scales with available liquidity vs ``min_liquidity_usd`` so thin books
contribute weakly. ``evaluate`` is pure and unit-tested.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.models import Side, SignalType
from app.schemas import OrderbookSnapshotData, SignalResult
from app.signals import SignalDetector
from app.utils import clamp


class OrderbookImbalanceDetector(SignalDetector):
    signal_name = "orderbook"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def evaluate(  # type: ignore[override]
        self, snapshot: OrderbookSnapshotData
    ) -> SignalResult:
        imbalance = snapshot.imbalance or 0.0
        total_depth = (snapshot.bid_depth or 0.0) + (snapshot.ask_depth or 0.0)
        confidence = clamp(total_depth / self.settings.min_liquidity_usd, 0.0, 1.0)

        side: Side | None = None
        if imbalance > 0:
            side = Side.BUY
        elif imbalance < 0:
            side = Side.SELL

        return SignalResult(
            signal_type=SignalType.ORDERBOOK,
            token_id=snapshot.token_id,
            market_id=snapshot.market_id,
            side=side,
            value=imbalance,
            score=clamp(abs(imbalance), 0.0, 1.0),
            confidence=confidence,
            details={
                "imbalance": round(imbalance, 4),
                "bid_depth": snapshot.bid_depth,
                "ask_depth": snapshot.ask_depth,
                "spread": snapshot.spread,
            },
        )
