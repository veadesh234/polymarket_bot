"""Position bookkeeping.

Tracks open positions, marks them to market, and exposes the aggregates the
:class:`~app.execution.risk_manager.RiskManager` needs: open-position count and
daily realized PnL. PnL is computed in probability terms: a YES share bought at
``price`` and marked at ``mark`` carries unrealized ``(mark - price) * size``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.database import session_scope
from app.logger import get_logger
from app.models import Position, PositionStatus, Side
from app.schemas import ExecutionResult

log = get_logger("positions")


def unrealized_pnl(side: Side, entry_price: float, mark_price: float, size: float) -> float:
    """Unrealized PnL for an open position (pure)."""
    if side == Side.BUY:
        return (mark_price - entry_price) * size
    return (entry_price - mark_price) * size


def _utc_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class PositionManager:
    async def record_fill(
        self,
        market_id: str | None,
        token_id: str | None,
        side: Side,
        price: float,
        size: float,
    ) -> int:
        """Open a position from a fill. Returns the position id."""
        position = Position(
            market_id=market_id,
            token_id=token_id,
            side=side,
            status=PositionStatus.OPEN,
            entry_price=price,
            current_price=price,
            size=size,
            notional_usd=price * size,
        )
        async with session_scope() as session:
            session.add(position)
            await session.flush()
            return position.id

    async def from_execution(self, result: ExecutionResult, command) -> int | None:
        """Open a position from a successful execution result."""
        if not result.success or result.fill_price is None:
            return None
        return await self.record_fill(
            command.market_id or None,
            command.token_id or None,
            command.side,
            result.fill_price,
            result.filled_size or 0.0,
        )

    async def open_count(self) -> int:
        async with session_scope() as session:
            result = await session.execute(
                select(func.count())
                .select_from(Position)
                .where(Position.status == PositionStatus.OPEN)
            )
            return int(result.scalar_one())

    async def daily_realized_pnl(self) -> float:
        """Realized PnL from positions closed since UTC midnight (signed)."""
        async with session_scope() as session:
            result = await session.execute(
                select(func.coalesce(func.sum(Position.realized_pnl), 0)).where(
                    Position.closed_at >= _utc_midnight()
                )
            )
            return float(result.scalar_one())

    async def mark_to_market(
        self, price_provider: Callable[[str], float | None]
    ) -> None:
        """Refresh ``current_price`` and ``unrealized_pnl`` for open positions."""
        async with session_scope() as session:
            result = await session.execute(
                select(Position).where(Position.status == PositionStatus.OPEN)
            )
            for pos in result.scalars().all():
                if pos.token_id is None:
                    continue
                mark = price_provider(pos.token_id)
                if mark is None:
                    continue
                pos.current_price = mark
                pos.unrealized_pnl = unrealized_pnl(
                    pos.side, pos.entry_price, mark, pos.size
                )

    async def close_position(self, position_id: int, exit_price: float) -> float | None:
        """Close a position at ``exit_price`` and persist realized PnL."""
        async with session_scope() as session:
            pos = await session.get(Position, position_id)
            if pos is None or pos.status == PositionStatus.CLOSED:
                return None
            realized = unrealized_pnl(pos.side, pos.entry_price, exit_price, pos.size)
            pos.realized_pnl = realized
            pos.unrealized_pnl = 0
            pos.current_price = exit_price
            pos.status = PositionStatus.CLOSED
            pos.closed_at = datetime.now(timezone.utc)
            return realized
