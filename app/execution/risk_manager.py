"""Risk management: dynamic sizing and pre-trade gating.

Sizing (:meth:`RiskManager.kelly_size`) is pure and implemented now: it applies
fractional Kelly and caps the result by per-trade %-of-capital and the absolute
auto-execute ceiling. The stateful gates — daily-loss limit, cooldown after
losses, concurrent-position cap, min-liquidity, and the stricter auto-execute
circuit breaker — require live DB/position state and land in Phase 7.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.logger import get_logger
from app.schemas import OpportunityResult, RiskDecision
from app.utils import kelly_fraction

log = get_logger("risk")


class RiskManager:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def kelly_size(
        self,
        fair_prob: float,
        market_price: float,
        bankroll: float | None = None,
        is_auto: bool = False,
    ) -> RiskDecision:
        """Compute a risk-capped position size (USD) from the Kelly fraction.

        Pipeline: full Kelly -> fractional-Kelly multiplier -> cap at
        ``max_pct_capital_per_trade`` of bankroll -> (if auto) cap at
        ``max_auto_execute_size_usd``.
        """
        s = self.settings
        bankroll = bankroll if bankroll is not None else s.bankroll_usd

        full_kelly = kelly_fraction(fair_prob, market_price)
        if full_kelly <= 0:
            return RiskDecision(
                approved=False, reason="no positive edge", kelly_fraction=0.0
            )

        frac = full_kelly * s.kelly_fraction
        size = frac * bankroll
        capped_by: str | None = None

        per_trade_cap = s.max_pct_capital_per_trade * bankroll
        if size > per_trade_cap:
            size = per_trade_cap
            capped_by = "max_pct_capital_per_trade"

        if is_auto and size > s.max_auto_execute_size_usd:
            size = s.max_auto_execute_size_usd
            capped_by = "max_auto_execute_size_usd"

        return RiskDecision(
            approved=size > 0,
            size_usd=round(size, 2),
            kelly_fraction=full_kelly,
            capped_by=capped_by,
        )

    async def evaluate(
        self, opportunity: OpportunityResult, is_auto: bool = False
    ) -> RiskDecision:
        """Full pre-trade risk evaluation (stateful gates land in Phase 7)."""
        raise NotImplementedError("RiskManager.evaluate is implemented in Phase 7")
