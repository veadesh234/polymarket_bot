"""Position bookkeeping (Phase 6/7).

Tracks open positions, marks them to market from the latest mid-price, computes
realized/unrealized PnL, and feeds aggregate exposure + daily PnL back to the
:class:`~app.execution.risk_manager.RiskManager`.
"""

from __future__ import annotations

from app.logger import get_logger
from app.schemas import ExecutionResult

log = get_logger("positions")


class PositionManager:
    async def open_or_update(self, execution: ExecutionResult) -> None:
        """Create or update a position from a fill."""
        raise NotImplementedError("PositionManager is implemented in Phase 6/7")

    async def mark_to_market(self) -> None:
        """Refresh unrealized PnL for all open positions."""
        raise NotImplementedError

    async def open_count(self) -> int:
        """Number of currently open positions (for the concurrency cap)."""
        raise NotImplementedError

    async def daily_realized_pnl(self) -> float:
        """Realized PnL since UTC midnight (for daily-loss limits)."""
        raise NotImplementedError
