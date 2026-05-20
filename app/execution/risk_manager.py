"""Risk management: dynamic sizing, pre-trade gating, and circuit breakers.

Sizing (:meth:`RiskManager.kelly_size` / :meth:`kelly_for_opportunity`) applies
fractional Kelly capped by per-trade %-of-capital and the auto-execute ceiling.

Pre-trade gating (:meth:`evaluate`) layers stateful controls on top:

* loss cooldown, max concurrent positions, daily-loss limit, min liquidity;
* a **stricter auto-execute circuit breaker** — a separate daily-loss limit and a
  trades-per-day frequency cap. When breached it force-disables auto-execution
  (subsequent auto signals fall back to manual alerts) until the next UTC day or
  an explicit reset.

The gate logic is a pure function (:func:`check_risk_gates`) and is unit-tested;
DB-derived state (open positions, daily realized PnL) comes from an injected
:class:`~app.execution.position_manager.PositionManager`.
"""

from __future__ import annotations

from datetime import date, datetime

from app.config import Settings, get_settings
from app.logger import get_logger
from app.models import Side
from app.schemas import OpportunityResult, RiskDecision
from app.utils import kelly_fraction, utcnow

log = get_logger("risk")


def check_risk_gates(
    *,
    kill_switch: bool,
    in_cooldown: bool,
    open_count: int,
    max_concurrent: int,
    daily_loss: float,
    max_daily_loss: float,
    liquidity: float | None,
    min_liquidity: float,
    is_auto: bool,
    auto_allowed: bool,
) -> tuple[bool, str | None]:
    """Pure pre-trade gate. ``daily_loss`` is a positive number (USD lost today)."""
    if kill_switch:
        return False, "kill switch engaged"
    if in_cooldown:
        return False, "loss cooldown active"
    if open_count >= max_concurrent:
        return False, f"max concurrent positions ({max_concurrent}) reached"
    if daily_loss >= max_daily_loss:
        return False, f"daily loss limit reached (${daily_loss:.2f})"
    if liquidity is not None and liquidity < min_liquidity:
        return False, f"insufficient liquidity (${liquidity:.2f} < ${min_liquidity:.2f})"
    if is_auto and not auto_allowed:
        return False, "auto-execute circuit breaker active"
    return True, None


class RiskManager:
    def __init__(
        self,
        settings: Settings | None = None,
        position_manager=None,
    ) -> None:
        self.settings = settings or get_settings()
        self.positions = position_manager
        self._last_loss_time: datetime | None = None
        self._auto_trades_today = 0
        self._auto_daily_loss = 0.0
        self._auto_breaker_tripped = False
        self._day: date = utcnow().date()

    # ------------------------------------------------------------- sizing
    def kelly_size(
        self,
        fair_prob: float,
        market_price: float,
        bankroll: float | None = None,
        is_auto: bool = False,
    ) -> RiskDecision:
        """Risk-capped position size (USD) from the Kelly fraction (BUY-oriented)."""
        s = self.settings
        bankroll = bankroll if bankroll is not None else s.bankroll_usd

        full_kelly = kelly_fraction(fair_prob, market_price)
        if full_kelly <= 0:
            return RiskDecision(
                approved=False, reason="no positive edge", kelly_fraction=0.0
            )

        size = full_kelly * s.kelly_fraction * bankroll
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

    def kelly_for_opportunity(
        self, opportunity: OpportunityResult, is_auto: bool = False
    ) -> RiskDecision:
        """Side-aware Kelly sizing (a SELL is sized as buying the complement)."""
        fair = opportunity.fair_value
        price = opportunity.market_price
        if fair is None or price is None or opportunity.side is None:
            return RiskDecision(approved=False, reason="missing price/fair/side")
        if opportunity.side == Side.BUY:
            p, c = fair, price
        else:
            p, c = 1.0 - fair, 1.0 - price
        if not 0.0 < c < 1.0:
            return RiskDecision(approved=False, reason="degenerate price")
        return self.kelly_size(p, c, is_auto=is_auto)

    # ------------------------------------------------- auto-exec breaker
    def _roll_day(self, now: datetime) -> None:
        if now.date() != self._day:
            self._day = now.date()
            self._auto_trades_today = 0
            self._auto_daily_loss = 0.0
            self._auto_breaker_tripped = False
            log.info("daily risk counters reset")

    def auto_execute_allowed(self, now: datetime | None = None) -> bool:
        """Whether auto-execution is currently permitted."""
        now = now or utcnow()
        self._roll_day(now)
        s = self.settings
        if not s.auto_execute_enabled or s.kill_switch:
            return False
        if self._auto_breaker_tripped:
            return False
        if self._auto_trades_today >= s.auto_execute_max_trades_per_day:
            return False
        if self._auto_daily_loss >= s.auto_execute_max_daily_loss_usd:
            return False
        return True

    def record_auto_execution(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        self._roll_day(now)
        self._auto_trades_today += 1

    def record_pnl(
        self, pnl: float, is_auto: bool, now: datetime | None = None
    ) -> None:
        """Feed realized PnL back into cooldown + circuit-breaker state."""
        now = now or utcnow()
        self._roll_day(now)
        if pnl < 0:
            self._last_loss_time = now
            if is_auto:
                self._auto_daily_loss += -pnl
                if (
                    self._auto_daily_loss
                    >= self.settings.auto_execute_max_daily_loss_usd
                ):
                    self.trip_auto_breaker()

    def trip_auto_breaker(self) -> None:
        if not self._auto_breaker_tripped:
            self._auto_breaker_tripped = True
            log.warning("auto-execute circuit breaker TRIPPED; auto-exec disabled")

    def reset_auto_breaker(self) -> None:
        self._auto_breaker_tripped = False

    def in_cooldown(self, now: datetime | None = None) -> bool:
        if self._last_loss_time is None:
            return False
        now = now or utcnow()
        return (now - self._last_loss_time).total_seconds() < self.settings.loss_cooldown_sec

    # ----------------------------------------------------- full evaluation
    async def _db_state(self) -> tuple[int, float]:
        """Return ``(open_count, daily_loss)`` from the position manager."""
        if self.positions is None:
            return 0, 0.0
        open_count = await self.positions.open_count()
        realized = await self.positions.daily_realized_pnl()
        daily_loss = -realized if realized < 0 else 0.0
        return open_count, daily_loss

    async def evaluate(
        self,
        opportunity: OpportunityResult,
        is_auto: bool = False,
        liquidity: float | None = None,
        now: datetime | None = None,
    ) -> RiskDecision:
        """Full stateful pre-trade evaluation: size then gate."""
        now = now or utcnow()
        self._roll_day(now)

        sizing = self.kelly_for_opportunity(opportunity, is_auto=is_auto)
        if not sizing.approved:
            return sizing  # no edge / bad inputs

        open_count, daily_loss = await self._db_state()
        ok, reason = check_risk_gates(
            kill_switch=self.settings.kill_switch,
            in_cooldown=self.in_cooldown(now),
            open_count=open_count,
            max_concurrent=self.settings.max_concurrent_positions,
            daily_loss=daily_loss,
            max_daily_loss=self.settings.max_daily_loss_usd,
            liquidity=liquidity,
            min_liquidity=self.settings.min_liquidity_usd,
            is_auto=is_auto,
            auto_allowed=self.auto_execute_allowed(now),
        )
        if not ok:
            return RiskDecision(
                approved=False,
                size_usd=0.0,
                reason=reason,
                kelly_fraction=sizing.kelly_fraction,
                capped_by=sizing.capped_by,
            )
        return sizing
