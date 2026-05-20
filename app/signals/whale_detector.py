"""Whale trade detector (Phase 3).

Triggers when a single fill exceeds the configured notional (default
``$10,000``) or share-count (default ``100,000``) threshold. Records the wallet
address and side so the smart-wallet model can weight it.
"""

from __future__ import annotations

from app.config import get_settings
from app.schemas import SignalResult, TradeEvent
from app.signals import SignalDetector


class WhaleDetector(SignalDetector):
    signal_name = "whale"

    def __init__(self) -> None:
        self.settings = get_settings()

    async def evaluate(self, trade: TradeEvent) -> SignalResult:  # type: ignore[override]
        raise NotImplementedError("WhaleDetector is implemented in Phase 3")
