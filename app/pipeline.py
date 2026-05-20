"""Signal pipeline and alert/execution branching.

This is the coordinator that ties the layers together. On each incoming trade it:

1. Runs the detectors for the affected token (whale, momentum, smart-wallet,
   order-book imbalance) and the fair-value ensemble.
2. Fuses them via the :class:`~app.signals.opportunity_score.OpportunityScorer`.
3. Branches on the resulting score (the spec's alerting flow):

   * **Auto-execute** — ``score >= AUTO_EXECUTE_THRESHOLD`` and auto-execute is
     enabled (and the kill switch is off): route to execution (Phase 6) and send
     the auto-executed WhatsApp alert.
   * **Semi-automated** — ``score >= ALERT_SCORE_THRESHOLD`` otherwise: send the
     manual alert requesting a ``BUY/SELL/IGNORE`` reply.
   * **Ignore** — below the alert threshold.

A per-token cooldown prevents alert spam. ``decide`` and the sizing/fair-value
helpers are pure and unit-tested; ``handle`` is tested with fakes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Protocol

from app.config import Settings, get_settings
from app.logger import get_logger
from app.models import Side, SignalType
from app.schemas import (
    MarketData,
    OpportunityResult,
    RiskDecision,
    SignalResult,
    TradeCommand,
    TradeEvent,
)
from app.signals.fair_value_model import FairValueModel
from app.signals.momentum_detector import MomentumDetector
from app.signals.opportunity_score import OpportunityScorer
from app.signals.orderbook_imbalance import OrderbookImbalanceDetector
from app.signals.smart_wallet_score import SmartWalletScorer
from app.signals.whale_detector import WhaleDetector
from app.execution.position_manager import PositionManager
from app.execution.risk_manager import RiskManager
from app.utils import clamp

log = get_logger("pipeline")

Action = Literal["auto", "alert", "ignore", "cooldown"]


class SnapshotProvider(Protocol):
    def __call__(self, token_id: str): ...


class SignalPipeline:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        scorer: OpportunityScorer | None = None,
        risk: RiskManager | None = None,
        position_manager: PositionManager | None = None,
        notifier=None,
        whale: WhaleDetector | None = None,
        momentum: MomentumDetector | None = None,
        orderbook: OrderbookImbalanceDetector | None = None,
        smart_wallet: SmartWalletScorer | None = None,
        fair_value: FairValueModel | None = None,
        snapshot_provider: SnapshotProvider | None = None,
        executor=None,
    ) -> None:
        self.settings = settings or get_settings()
        self.scorer = scorer or OpportunityScorer(self.settings)
        self.positions = position_manager
        self.risk = risk or RiskManager(self.settings, position_manager=position_manager)
        self.notifier = notifier
        self.whale = whale or WhaleDetector(self.settings)
        self.momentum = momentum or MomentumDetector(self.settings)
        self.orderbook = orderbook or OrderbookImbalanceDetector(self.settings)
        self.smart_wallet = smart_wallet or SmartWalletScorer(self.settings)
        self.fair_value = fair_value or FairValueModel()
        self.snapshot_provider = snapshot_provider
        self.executor = executor
        self._last_alert: dict[str, datetime] = {}
        self.market_labels: dict[str, str] = {}

    # ------------------------------------------------------------ helpers
    def update_market_labels(self, markets: list[MarketData]) -> None:
        for m in markets:
            if m.question:
                self.market_labels[m.condition_id] = m.question[:60]

    def _label(self, market_id: str | None) -> str:
        if market_id and market_id in self.market_labels:
            return self.market_labels[market_id]
        return market_id or "?"

    def fair_value_signal(
        self, fair_prob: float, market_price: float
    ) -> SignalResult:
        """Convert a fair-value estimate + market price into a signal."""
        edge = fair_prob - market_price
        side = Side.BUY if edge > 0 else Side.SELL if edge < 0 else None
        score = clamp(abs(edge) / self.settings.fair_value_edge_scale, 0.0, 1.0)
        return SignalResult(
            signal_type=SignalType.FAIR_VALUE,
            side=side,
            value=fair_prob,
            score=score,
            details={"edge": round(edge, 5), "fair_value": fair_prob},
        )

    def _market_price(self, trade: TradeEvent) -> float | None:
        if self.snapshot_provider is not None and trade.token_id:
            snap = self.snapshot_provider(trade.token_id)
            if snap is not None and snap.mid_price is not None:
                return snap.mid_price
        return trade.price

    def kelly_decision(self, opportunity: OpportunityResult, is_auto: bool) -> RiskDecision:
        """Side-aware Kelly sizing (delegates to the risk manager)."""
        return self.risk.kelly_for_opportunity(opportunity, is_auto=is_auto)

    def _liquidity(self, token_id: str | None) -> float | None:
        if self.snapshot_provider is not None and token_id:
            snap = self.snapshot_provider(token_id)
            if snap is not None:
                return (snap.bid_depth or 0.0) + (snap.ask_depth or 0.0)
        return None

    # ----------------------------------------------------------- core flow
    async def gather_signals(
        self, trade: TradeEvent, market_price: float | None
    ) -> tuple[list[SignalResult], float | None]:
        signals: list[SignalResult] = []
        signals.append(await self.whale.evaluate(trade))

        self.momentum.ingest(trade)
        if trade.token_id:
            signals.append(await self.momentum.evaluate(trade.token_id))

        if trade.taker_address:
            signals.append(
                await self.smart_wallet.score_from_db(
                    trade.taker_address, trade.side
                )
            )

        if self.snapshot_provider is not None and trade.token_id:
            snap = self.snapshot_provider(trade.token_id)
            if snap is not None:
                signals.append(await self.orderbook.evaluate(snap))

        fair_prob: float | None = None
        if trade.token_id:
            est = await self.fair_value.estimate(trade.token_id)
            if est is not None:
                fair_prob = est.probability
                if market_price is not None:
                    signals.append(self.fair_value_signal(fair_prob, market_price))
        return signals, fair_prob

    async def evaluate(self, trade: TradeEvent) -> OpportunityResult:
        market_price = self._market_price(trade)
        signals, fair_prob = await self.gather_signals(trade, market_price)
        return self.scorer.score(
            signals,
            market_price=market_price,
            fair_value=fair_prob,
            market_id=trade.market_id,
            token_id=trade.token_id,
        )

    def decide(self, opportunity: OpportunityResult) -> Action:
        if self.settings.kill_switch:
            return "ignore"
        # Auto only if the score clears the bar AND the circuit breaker permits it.
        if self.scorer.should_auto_execute(opportunity) and self.risk.auto_execute_allowed():
            return "auto"
        if self.scorer.should_alert(opportunity):
            return "alert"
        return "ignore"

    def _cooldown_ok(self, token_id: str | None, now: datetime) -> bool:
        if token_id is None:
            return True
        last = self._last_alert.get(token_id)
        if last is None:
            return True
        return (now - last).total_seconds() >= self.settings.alert_cooldown_sec

    async def handle(
        self, opportunity: OpportunityResult, now: datetime | None = None
    ) -> Action:
        """Branch on the score and dispatch the appropriate alert/execution."""
        now = now or datetime.now(timezone.utc)
        action = self.decide(opportunity)
        if action == "ignore":
            return action
        if not self._cooldown_ok(opportunity.token_id, now):
            return "cooldown"

        label = self._label(opportunity.market_id)
        liquidity = self._liquidity(opportunity.token_id)

        if action == "auto":
            decision = await self.risk.evaluate(
                opportunity, is_auto=True, liquidity=liquidity, now=now
            )
            if decision.approved and decision.size_usd > 0:
                self._last_alert[opportunity.token_id] = now
                await self._execute_auto(opportunity, decision.size_usd, label, now)
                log.info(
                    "alert=auto token={} score={:.2f} size=${:.2f}",
                    opportunity.token_id,
                    opportunity.score,
                    decision.size_usd,
                )
                return "auto"
            # Risk/breaker rejected the auto trade -> downgrade to a manual alert.
            log.warning(
                "auto-exec rejected by risk ({}); downgrading to manual",
                decision.reason,
            )
            action = "alert"

        sizing = self.kelly_decision(opportunity, is_auto=False)
        suggested = sizing.size_usd if sizing.approved else 0.0
        self._last_alert[opportunity.token_id] = now
        if self.notifier is not None:
            await self.notifier.send_manual_alert(
                opportunity, suggested, market_label=label
            )
        log.info(
            "alert=manual token={} score={:.2f} size=${:.2f}",
            opportunity.token_id,
            opportunity.score,
            suggested,
        )
        return "alert"

    async def _execute_auto(
        self,
        opportunity: OpportunityResult,
        size_usd: float,
        label: str,
        now: datetime,
    ) -> None:
        exec_price = opportunity.market_price or 0.0
        if (
            self.executor is not None
            and opportunity.token_id
            and opportunity.side is not None
        ):
            command = TradeCommand(
                market_id=opportunity.market_id or "",
                token_id=opportunity.token_id,
                side=opportunity.side,
                size_usd=size_usd,
                reference_price=opportunity.market_price,
                limit_price=opportunity.market_price,
            )
            result = await self.executor.execute(command)
            if result.fill_price:
                exec_price = result.fill_price
            if result.success:
                self.risk.record_auto_execution(now)
                if self.positions is not None:
                    await self.positions.from_execution(result, command)
            else:
                log.warning("auto-exec not filled: {} ({})", result.status, result.error)
        else:
            log.warning("auto-exec decided but no executor/side available")
        if self.notifier is not None:
            await self.notifier.send_auto_executed(
                opportunity, size_usd, exec_price, market_label=label
            )

    async def on_trade(self, trade: TradeEvent) -> None:
        """Trade-stream callback entrypoint."""
        try:
            opportunity = await self.evaluate(trade)
            await self.handle(opportunity)
        except Exception as exc:  # noqa: BLE001
            log.exception("pipeline on_trade failed: {}", exc)
