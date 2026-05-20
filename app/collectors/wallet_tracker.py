"""Wallet performance tracker.

Computes per-wallet performance from observed trades joined against resolved
market outcomes: win rate, average per-share edge, realized PnL, a Sharpe-like
ratio of per-trade returns, and a blended ``smart_score`` in ``[0, 1]``. Wallets
with enough settled trades and a high enough score are flagged ``is_smart`` so
the signal pipeline can weight their activity.

:func:`compute_wallet_stats` and :func:`resolutions_from_markets` are pure and
unit-tested; :meth:`WalletTracker.run` wires them to the DB.
"""

from __future__ import annotations

import asyncio
import statistics
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collectors import BaseCollector
from app.config import get_settings
from app.database import session_scope
from app.models import Market, Side, Trade, Wallet
from app.schemas import TradeEvent, WalletStats
from app.utils import clamp


def resolutions_from_markets(markets: list[Market]) -> dict[str, float]:
    """Build a ``token_id -> resolved_price`` map from closed markets.

    Only closed markets whose tokens carry a ``resolved_price`` contribute.
    """
    out: dict[str, float] = {}
    for m in markets:
        if not m.closed or not m.tokens:
            continue
        for t in m.tokens:
            tid = t.get("token_id")
            rp = t.get("resolved_price")
            if tid is not None and rp is not None:
                out[str(tid)] = float(rp)
    return out


def _trade_pnl(trade: TradeEvent, final: float) -> tuple[float, float, float]:
    """Return ``(pnl, per_share_edge, return_on_notional)`` for a settled trade.

    A YES share pays ``final`` (1.0 or 0.0) at resolution. Buying at ``price``
    earns ``(final - price)`` per share; selling earns the inverse.
    """
    notional = trade.price * trade.size
    if trade.side == Side.SELL:
        edge = trade.price - final
    else:  # default/None treated as BUY exposure
        edge = final - trade.price
    pnl = edge * trade.size
    ret = pnl / notional if notional > 0 else 0.0
    return pnl, edge, ret


def compute_wallet_stats(
    address: str,
    trades: list[TradeEvent],
    resolutions: dict[str, float],
    min_trades: int,
    score_threshold: float,
) -> WalletStats:
    """Compute performance stats for one wallet (pure)."""
    settled = [t for t in trades if t.token_id in resolutions]

    if not settled:
        return WalletStats(
            address=address,
            total_trades=len(trades),
            win_rate=None,
            avg_edge=None,
            realized_pnl=0.0,
            sharpe=None,
            smart_score=0.0,
            is_smart=False,
        )

    pnls: list[float] = []
    edges: list[float] = []
    returns: list[float] = []
    wins = 0
    for t in settled:
        pnl, edge, ret = _trade_pnl(t, resolutions[t.token_id])
        pnls.append(pnl)
        edges.append(edge)
        returns.append(ret)
        if pnl > 0:
            wins += 1

    n = len(settled)
    win_rate = wins / n
    avg_edge = statistics.fmean(edges)
    realized_pnl = sum(pnls)
    sharpe = None
    if n >= 2:
        std = statistics.pstdev(returns)
        if std > 0:
            sharpe = statistics.fmean(returns) / std

    # Blend into a [0,1] smart score.
    wr_comp = win_rate
    edge_comp = clamp(0.5 + avg_edge, 0.0, 1.0)
    sharpe_comp = clamp(0.5 + (sharpe or 0.0) / 4.0, 0.0, 1.0)
    smart_score = clamp(0.4 * wr_comp + 0.3 * edge_comp + 0.3 * sharpe_comp, 0.0, 1.0)

    is_smart = n >= min_trades and smart_score >= score_threshold

    return WalletStats(
        address=address,
        total_trades=len(trades),
        win_rate=win_rate,
        avg_edge=avg_edge,
        realized_pnl=realized_pnl,
        sharpe=sharpe,
        smart_score=smart_score,
        is_smart=is_smart,
    )


class WalletTracker(BaseCollector):
    name = "wallet"

    def __init__(self) -> None:
        super().__init__()
        self.settings = get_settings()

    async def _load_resolutions(self) -> dict[str, float]:
        async with session_scope() as session:
            result = await session.execute(
                select(Market).where(Market.closed.is_(True))
            )
            markets = list(result.scalars().all())
        return resolutions_from_markets(markets)

    async def _recent_wallets(self, since: datetime) -> list[str]:
        async with session_scope() as session:
            result = await session.execute(
                select(Trade.taker_address)
                .where(Trade.time >= since, Trade.taker_address.is_not(None))
                .distinct()
            )
            return [row[0] for row in result.all() if row[0]]

    async def _wallet_trades(self, address: str) -> list[TradeEvent]:
        async with session_scope() as session:
            result = await session.execute(
                select(Trade).where(Trade.taker_address == address)
            )
            return [TradeEvent.model_validate(t) for t in result.scalars().all()]

    async def refresh_wallet(
        self, address: str, resolutions: dict[str, float] | None = None
    ) -> WalletStats:
        """Recompute and persist statistics for a single wallet."""
        if resolutions is None:
            resolutions = await self._load_resolutions()
        trades = await self._wallet_trades(address)
        stats = compute_wallet_stats(
            address,
            trades,
            resolutions,
            self.settings.smart_wallet_min_trades,
            self.settings.smart_wallet_score_threshold,
        )
        await self._persist(stats)
        return stats

    async def _persist(self, stats: WalletStats) -> None:
        values = {
            "address": stats.address,
            "total_trades": stats.total_trades,
            "win_rate": stats.win_rate,
            "avg_edge": stats.avg_edge,
            "realized_pnl": stats.realized_pnl,
            "sharpe": stats.sharpe,
            "smart_score": stats.smart_score,
            "is_smart": stats.is_smart,
            "last_seen": datetime.now(timezone.utc),
        }
        stmt = pg_insert(Wallet).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Wallet.address],
            set_={k: stmt.excluded[k] for k in values if k != "address"},
        )
        async with session_scope() as session:
            await session.execute(stmt)

    async def run(self) -> None:
        lookback = timedelta(days=30)
        while not self._stop.is_set():
            try:
                resolutions = await self._load_resolutions()
                since = datetime.now(timezone.utc) - lookback
                wallets = await self._recent_wallets(since)
                for address in wallets:
                    await self.refresh_wallet(address, resolutions)
                if wallets:
                    self.log.info("refreshed {} wallets", len(wallets))
            except Exception as exc:  # noqa: BLE001
                self.log.exception("wallet refresh failed: {}", exc)
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self.settings.wallet_refresh_interval_sec,
                )
            except asyncio.TimeoutError:
                pass
