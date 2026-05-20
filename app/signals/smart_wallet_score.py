"""Smart-wallet scoring model (Phase 3).

Ranks wallets by a blend of win rate, average edge, realized PnL, and a
Sharpe-like ratio of per-trade returns. Produces a per-wallet ``smart_score`` in
``[0, 1]`` and flags wallets above a percentile cutoff as "smart". When a
flagged wallet trades, this contributes to the opportunity score.
"""

from __future__ import annotations

from app.config import get_settings
from app.schemas import SignalResult, WalletStats
from app.signals import SignalDetector


class SmartWalletScorer(SignalDetector):
    signal_name = "smart_wallet"

    def __init__(self) -> None:
        self.settings = get_settings()

    def compute_stats(self, address: str) -> WalletStats:
        """Compute win rate / edge / PnL / Sharpe for a wallet from its trades."""
        raise NotImplementedError("SmartWalletScorer is implemented in Phase 3")

    async def evaluate(self, address: str) -> SignalResult:  # type: ignore[override]
        raise NotImplementedError("SmartWalletScorer is implemented in Phase 3")
