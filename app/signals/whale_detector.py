"""Whale trade detector.

Triggers when a single fill exceeds the configured notional (default ``$10,000``)
or share-count (default ``100,000``) threshold. The score saturates: a trade at
exactly the threshold scores ``0.5`` and one at ``whale_full_multiple`` x the
threshold scores ``1.0``. The recommended side mirrors the whale's own side.

``evaluate`` is pure (no I/O) and unit-tested.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.models import SignalType
from app.schemas import SignalResult, TradeEvent
from app.signals import SignalDetector
from app.utils import clamp


class WhaleDetector(SignalDetector):
    signal_name = "whale"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def evaluate(self, trade: TradeEvent) -> SignalResult:  # type: ignore[override]
        s = self.settings
        notional_ratio = trade.notional / s.whale_notional_usd
        share_ratio = trade.size / s.whale_share_count
        ratio = max(notional_ratio, share_ratio)

        triggered = ratio >= 1.0
        if triggered:
            # ratio 1x -> 0.5, ratio == whale_full_multiple -> 1.0 (linear ramp)
            span = max(s.whale_full_multiple - 1.0, 1e-9)
            score = clamp(0.5 + 0.5 * (ratio - 1.0) / span, 0.0, 1.0)
        else:
            score = 0.0

        return SignalResult(
            signal_type=SignalType.WHALE,
            token_id=trade.token_id,
            market_id=trade.market_id,
            side=trade.side if triggered else None,
            value=trade.notional,
            score=score,
            confidence=1.0 if triggered else 0.0,
            details={
                "notional": trade.notional,
                "size": trade.size,
                "notional_ratio": round(notional_ratio, 4),
                "share_ratio": round(share_ratio, 4),
                "wallet": trade.taker_address,
                "triggered": triggered,
            },
        )
