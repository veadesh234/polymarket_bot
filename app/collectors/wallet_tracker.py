"""Wallet activity tracker (Phase 2).

Backfills and incrementally updates per-wallet trade history from the Polymarket
data API / on-chain activity, feeding the smart-wallet scoring model. Resolved
market outcomes are joined in to compute realized PnL and win rate.
"""

from __future__ import annotations

from app.collectors import BaseCollector
from app.schemas import WalletStats


class WalletTracker(BaseCollector):
    name = "wallet"

    async def run(self) -> None:  # pragma: no cover - Phase 2
        raise NotImplementedError("WalletTracker is implemented in Phase 2")

    async def refresh_wallet(self, address: str) -> WalletStats:
        """Recompute and persist statistics for a single wallet."""
        raise NotImplementedError
