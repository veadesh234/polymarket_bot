"""Smart-wallet signal.

The heavy lifting (computing win rate / edge / PnL / Sharpe / ``smart_score`` and
flagging ``is_smart``) is done by the wallet tracker, which persists per-wallet
stats to the ``wallets`` table. This detector turns a wallet's standing into a
signal contribution when that wallet trades: a flagged smart wallet's ``smart_score``
flows through at full confidence; an unflagged wallet contributes weakly.

``evaluate`` is pure; :meth:`score_from_db` looks the wallet up.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.database import session_scope
from app.models import Side, SignalType, Wallet
from app.schemas import SignalResult, WalletStats
from app.signals import SignalDetector


class SmartWalletScorer(SignalDetector):
    signal_name = "smart_wallet"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def evaluate(  # type: ignore[override]
        self, stats: WalletStats, side: Side | None = None
    ) -> SignalResult:
        score = stats.smart_score or 0.0
        confidence = 1.0 if stats.is_smart else 0.4
        return SignalResult(
            signal_type=SignalType.SMART_WALLET,
            side=side,
            value=score,
            score=score,
            confidence=confidence,
            details={
                "address": stats.address,
                "is_smart": stats.is_smart,
                "win_rate": stats.win_rate,
                "avg_edge": stats.avg_edge,
                "sharpe": stats.sharpe,
                "total_trades": stats.total_trades,
            },
        )

    async def score_from_db(
        self, address: str, side: Side | None = None
    ) -> SignalResult:
        """Load the wallet's persisted stats and evaluate; zero if unknown."""
        async with session_scope() as session:
            wallet = await session.get(Wallet, address)
        if wallet is None:
            return SignalResult(
                signal_type=SignalType.SMART_WALLET,
                side=side,
                score=0.0,
                confidence=0.0,
                details={"address": address, "known": False},
            )
        return await self.evaluate(WalletStats.model_validate(wallet), side=side)
