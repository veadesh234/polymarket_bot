"""Event-driven backtester.

Replays stored ``trades`` (and, optionally, ``orderbook_snapshots``)
chronologically through the **same** detector -> opportunity-score -> Kelly-sizing
logic used live, simulates a slippage-adjusted fill whenever a signal clears the
alert threshold, then settles every simulated trade against resolved market
outcomes and reports performance metrics.

To stay deterministic and DB-free for testing, the engine reuses the *pure*
signal logic (whale, momentum, order-book imbalance, smart-wallet) and computes
fair value from an in-replay EWMA of trade prices — rather than the live
DB-reading sources. :meth:`Backtester.run` works on in-memory event lists;
:meth:`Backtester.run_from_db` loads them from the database first.

:func:`compute_metrics` and the settlement math are pure and unit-tested.
"""

from __future__ import annotations

import statistics
from datetime import datetime

from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.execution.risk_manager import RiskManager
from app.execution.trade_executor import limit_price_with_slippage
from app.logger import get_logger
from app.models import Side, SignalType
from app.schemas import (
    OrderbookSnapshotData,
    SignalResult,
    TradeEvent,
    WalletStats,
)
from app.signals.fair_value_model import ewma_probability
from app.signals.momentum_detector import MomentumDetector
from app.signals.opportunity_score import OpportunityScorer
from app.signals.orderbook_imbalance import OrderbookImbalanceDetector
from app.signals.smart_wallet_score import SmartWalletScorer
from app.signals.whale_detector import WhaleDetector
from app.utils import clamp

log = get_logger("backtester")


class BacktestTrade(BaseModel):
    time: datetime
    token_id: str
    side: Side
    entry_price: float
    size_usd: float
    shares: float
    score: float
    final_price: float | None = None
    pnl: float | None = None


class BacktestResult(BaseModel):
    num_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float | None = None
    total_pnl: float = 0.0
    total_invested: float = 0.0
    roi: float | None = None
    avg_edge: float | None = None
    sharpe: float | None = None
    max_drawdown: float = 0.0
    trades: list[BacktestTrade] = Field(default_factory=list)


def settle_pnl(side: Side, entry_price: float, final_price: float, shares: float) -> float:
    """Realized PnL for a settled binary position (pure)."""
    if side == Side.BUY:
        return (final_price - entry_price) * shares
    return (entry_price - final_price) * shares


def max_drawdown(pnls: list[float]) -> float:
    """Largest peak-to-trough drop of the cumulative PnL curve (>= 0)."""
    cum = 0.0
    peak = 0.0
    worst = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        worst = min(worst, cum - peak)
    return -worst


def compute_metrics(trades: list[BacktestTrade]) -> BacktestResult:
    """Aggregate settled trades into performance metrics (pure)."""
    settled = [t for t in trades if t.pnl is not None]
    result = BacktestResult(trades=trades)
    if not settled:
        return result

    pnls = [t.pnl for t in settled]
    returns = [
        (t.pnl / t.size_usd) for t in settled if t.size_usd > 0
    ]
    edges = [
        (t.final_price - t.entry_price)
        if t.side == Side.BUY
        else (t.entry_price - t.final_price)
        for t in settled
    ]

    result.num_trades = len(settled)
    result.wins = sum(1 for p in pnls if p > 0)
    result.losses = sum(1 for p in pnls if p < 0)
    result.win_rate = result.wins / result.num_trades
    result.total_pnl = sum(pnls)
    result.total_invested = sum(t.size_usd for t in settled)
    result.roi = (
        result.total_pnl / result.total_invested
        if result.total_invested > 0
        else None
    )
    result.avg_edge = statistics.fmean(edges)
    if len(returns) >= 2:
        std = statistics.pstdev(returns)
        if std > 0:
            result.sharpe = statistics.fmean(returns) / std
    result.max_drawdown = max_drawdown(pnls)
    return result


class Backtester:
    def __init__(
        self,
        settings: Settings | None = None,
        scorer: OpportunityScorer | None = None,
        risk: RiskManager | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.scorer = scorer or OpportunityScorer(self.settings)
        self.risk = risk or RiskManager(self.settings)
        self.whale = WhaleDetector(self.settings)
        self.momentum = MomentumDetector(self.settings)
        self.orderbook = OrderbookImbalanceDetector(self.settings)
        self.smart_wallet = SmartWalletScorer(self.settings)

    def _fair_value_signal(self, fair_prob: float, market_price: float) -> SignalResult:
        edge = fair_prob - market_price
        side = Side.BUY if edge > 0 else Side.SELL if edge < 0 else None
        return SignalResult(
            signal_type=SignalType.FAIR_VALUE,
            side=side,
            value=fair_prob,
            score=clamp(abs(edge) / self.settings.fair_value_edge_scale, 0.0, 1.0),
        )

    async def run(
        self,
        trades: list[TradeEvent],
        resolutions: dict[str, float],
        snapshot_for: "callable | None" = None,
        wallet_stats: dict[str, WalletStats] | None = None,
    ) -> BacktestResult:
        """Replay ``trades`` and settle simulated entries against ``resolutions``.

        ``snapshot_for(token_id, time)`` optionally supplies an order-book
        snapshot for the imbalance signal; ``wallet_stats`` optionally supplies
        per-wallet standing for the smart-wallet signal.
        """
        trades = sorted(trades, key=lambda t: t.time)
        price_hist: dict[str, list[tuple[datetime, float]]] = {}
        last_entry: dict[str, datetime] = {}
        simulated: list[BacktestTrade] = []
        s = self.settings

        for trade in trades:
            if trade.token_id is None:
                continue
            token = trade.token_id
            price_hist.setdefault(token, []).append((trade.time, trade.price))
            self.momentum.ingest(trade)
            market_price = trade.price

            signals: list[SignalResult] = [await self.whale.evaluate(trade)]
            signals.append(await self.momentum.evaluate(token))

            if wallet_stats and trade.taker_address in (wallet_stats or {}):
                signals.append(
                    await self.smart_wallet.evaluate(
                        wallet_stats[trade.taker_address], side=trade.side
                    )
                )

            if snapshot_for is not None:
                snap: OrderbookSnapshotData | None = snapshot_for(token, trade.time)
                if snap is not None:
                    signals.append(await self.orderbook.evaluate(snap))

            fair_prob: float | None = None
            pts = price_hist[token]
            if len(pts) >= s.fair_value_min_trades:
                fair_prob = ewma_probability(pts, s.ewma_halflife_sec, now=trade.time)
                if fair_prob is not None:
                    signals.append(self._fair_value_signal(fair_prob, market_price))

            opp = self.scorer.score(
                signals,
                market_price=market_price,
                fair_value=fair_prob,
                market_id=trade.market_id,
                token_id=token,
            )

            if opp.score < s.alert_score_threshold or opp.side is None:
                continue
            # per-token cooldown
            prev = last_entry.get(token)
            if prev is not None and (trade.time - prev).total_seconds() < s.alert_cooldown_sec:
                continue

            sizing = self.risk.kelly_for_opportunity(opp, is_auto=False)
            if not sizing.approved or sizing.size_usd <= 0:
                continue

            entry = limit_price_with_slippage(
                opp.side, market_price, s.slippage_tolerance, s.price_tick_size
            )
            shares = sizing.size_usd / entry if entry > 0 else 0.0
            if shares <= 0:
                continue

            last_entry[token] = trade.time
            simulated.append(
                BacktestTrade(
                    time=trade.time,
                    token_id=token,
                    side=opp.side,
                    entry_price=entry,
                    size_usd=sizing.size_usd,
                    shares=shares,
                    score=opp.score,
                )
            )

        # Settlement against resolved outcomes.
        for bt in simulated:
            final = resolutions.get(bt.token_id)
            if final is None:
                continue
            bt.final_price = final
            bt.pnl = settle_pnl(bt.side, bt.entry_price, final, bt.shares)

        result = compute_metrics(simulated)
        log.info(
            "backtest: {} trades, win_rate={}, pnl={:.2f}, roi={}",
            result.num_trades,
            f"{result.win_rate:.2%}" if result.win_rate is not None else "n/a",
            result.total_pnl,
            f"{result.roi:.2%}" if result.roi is not None else "n/a",
        )
        return result

    async def run_from_db(
        self, start: datetime, end: datetime
    ) -> BacktestResult:  # pragma: no cover - integration
        """Load trades + resolved outcomes from the DB and replay ``[start, end]``."""
        from sqlalchemy import select

        from app.collectors.wallet_tracker import resolutions_from_markets
        from app.database import session_scope
        from app.models import Market, Trade

        async with session_scope() as session:
            rows = await session.execute(
                select(Trade)
                .where(Trade.time >= start, Trade.time <= end)
                .order_by(Trade.time)
            )
            trades = [TradeEvent.model_validate(t) for t in rows.scalars().all()]
            markets = (
                (await session.execute(select(Market).where(Market.closed.is_(True))))
                .scalars()
                .all()
            )
        resolutions = resolutions_from_markets(list(markets))
        return await self.run(trades, resolutions)
