"""Dual-timeframe momentum detector (Phase 3).

* Fast track (breaking news): price move > ~4-5 pp within 1-2 minutes.
* Slow track (narrative shift): price move > ~4-5 pp within 10-15 minutes.

Both require volume > ``momentum_volume_multiple`` x the rolling baseline to
filter out thin, illiquid moves.
"""

from __future__ import annotations

from app.config import get_settings
from app.schemas import SignalResult
from app.signals import SignalDetector


class MomentumDetector(SignalDetector):
    signal_name = "momentum"

    def __init__(self) -> None:
        self.settings = get_settings()

    async def evaluate(self, token_id: str) -> SignalResult:  # type: ignore[override]
        raise NotImplementedError("MomentumDetector is implemented in Phase 3")
