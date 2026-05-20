"""SQLAlchemy ORM models (SQLAlchemy 2.0 typed declarative style).

Two tables are high-frequency time-series and are promoted to **TimescaleDB
hypertables** in :func:`app.database.create_hypertables`:

* ``trades`` — every CLOB fill we observe.
* ``orderbook_snapshots`` — periodic L2 book snapshots.

TimescaleDB requires the time partitioning column to be part of any unique
index, so those two tables use a composite ``(time, id)`` primary key.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


# --------------------------------------------------------------------- enums
class Side(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"


class SignalType(str, enum.Enum):
    WHALE = "whale"
    SMART_WALLET = "smart_wallet"
    MOMENTUM = "momentum"
    ORDERBOOK = "orderbook"
    FAIR_VALUE = "fair_value"
    COMPOSITE = "composite"


class AlertStatus(str, enum.Enum):
    SENT = "sent"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    AUTO_EXECUTED = "auto_executed"
    ERROR = "error"


class PositionStatus(str, enum.Enum):
    OPEN = "open"
    CLOSED = "closed"


class OrderType(str, enum.Enum):
    LIMIT = "limit"
    MARKET = "market"


class ExecutionMode(str, enum.Enum):
    MANUAL = "manual"
    AUTO = "auto"


class ExecutionStatus(str, enum.Enum):
    PENDING = "pending"
    OPEN = "open"
    MATCHED = "matched"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    FAILED = "failed"


def _ts_col(**kw) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), **kw)


# -------------------------------------------------------------------- markets
class Market(Base):
    __tablename__ = "markets"

    condition_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    question_id: Mapped[str | None] = mapped_column(String(80))
    slug: Mapped[str | None] = mapped_column(String(255), index=True)
    question: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(80), index=True)
    # [{"token_id": "...", "outcome": "Yes"}, ...]
    tokens: Mapped[list | None] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)
    neg_risk: Mapped[bool] = mapped_column(Boolean, default=False)
    min_tick_size: Mapped[float | None] = mapped_column(Float)
    end_date: Mapped[datetime | None] = _ts_col()
    raw: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())
    updated_at: Mapped[datetime] = _ts_col(
        server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------- trades
class Trade(Base):
    __tablename__ = "trades"

    # Composite PK required for the TimescaleDB hypertable partition column.
    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, nullable=False
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    trade_id: Mapped[str | None] = mapped_column(String(120), index=True)
    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80), index=True)
    side: Mapped[Side | None] = mapped_column(SAEnum(Side, name="side_enum"))
    price: Mapped[float] = mapped_column(Float)
    size: Mapped[float] = mapped_column(Float)  # shares
    notional: Mapped[float] = mapped_column(Float)  # USD
    maker_address: Mapped[str | None] = mapped_column(String(64), index=True)
    taker_address: Mapped[str | None] = mapped_column(String(64), index=True)
    tx_hash: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())

    __table_args__ = (
        Index("ix_trades_market_time", "market_id", "time"),
        Index("ix_trades_taker_time", "taker_address", "time"),
    )


# ------------------------------------------------------- orderbook_snapshots
class OrderbookSnapshot(Base):
    __tablename__ = "orderbook_snapshots"

    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, nullable=False
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80), index=True)
    best_bid: Mapped[float | None] = mapped_column(Float)
    best_ask: Mapped[float | None] = mapped_column(Float)
    mid_price: Mapped[float | None] = mapped_column(Float)
    micro_price: Mapped[float | None] = mapped_column(Float)
    spread: Mapped[float | None] = mapped_column(Float)
    bid_depth: Mapped[float | None] = mapped_column(Float)  # USD within N levels
    ask_depth: Mapped[float | None] = mapped_column(Float)
    imbalance: Mapped[float | None] = mapped_column(Float)  # (bid-ask)/(bid+ask)
    bids: Mapped[list | None] = mapped_column(JSONB)  # [[price, size], ...]
    asks: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())

    __table_args__ = (Index("ix_obs_token_time", "token_id", "time"),)


# -------------------------------------------------------------------- wallets
class Wallet(Base):
    __tablename__ = "wallets"

    address: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str | None] = mapped_column(String(120))
    first_seen: Mapped[datetime | None] = _ts_col()
    last_seen: Mapped[datetime | None] = _ts_col()
    total_trades: Mapped[int] = mapped_column(Integer, default=0)
    win_count: Mapped[int] = mapped_column(Integer, default=0)
    loss_count: Mapped[int] = mapped_column(Integer, default=0)
    win_rate: Mapped[float | None] = mapped_column(Float)
    avg_edge: Mapped[float | None] = mapped_column(Float)
    realized_pnl: Mapped[float] = mapped_column(Numeric(20, 6), default=0)
    sharpe: Mapped[float | None] = mapped_column(Float)
    smart_score: Mapped[float | None] = mapped_column(Float, index=True)
    is_smart: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    updated_at: Mapped[datetime] = _ts_col(
        server_default=func.now(), onupdate=func.now()
    )


# -------------------------------------------------------------------- signals
class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    time: Mapped[datetime] = _ts_col(server_default=func.now(), index=True)
    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80), index=True)
    signal_type: Mapped[SignalType] = mapped_column(
        SAEnum(SignalType, name="signal_type_enum"), index=True
    )
    side: Mapped[Side | None] = mapped_column(SAEnum(Side, name="side_enum"))
    value: Mapped[float | None] = mapped_column(Float)  # raw signal value
    score: Mapped[float | None] = mapped_column(Float)  # normalized [0,1]
    details: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())


# --------------------------------------------------------------------- alerts
class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id"))
    time: Mapped[datetime] = _ts_col(server_default=func.now(), index=True)
    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80))
    channel: Mapped[str] = mapped_column(String(40), default="whatsapp")
    status: Mapped[AlertStatus] = mapped_column(
        SAEnum(AlertStatus, name="alert_status_enum"),
        default=AlertStatus.SENT,
        index=True,
    )
    # Price quoted to the user when the alert was sent (stale-quote protection).
    quoted_price: Mapped[float | None] = mapped_column(Float)
    suggested_size_usd: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    payload: Mapped[dict | None] = mapped_column(JSONB)
    message_sid: Mapped[str | None] = mapped_column(String(80))
    response: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())
    resolved_at: Mapped[datetime | None] = _ts_col()

    signal: Mapped["Signal | None"] = relationship()


# ------------------------------------------------------------------ positions
class Position(Base):
    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80), index=True)
    side: Mapped[Side] = mapped_column(SAEnum(Side, name="side_enum"))
    status: Mapped[PositionStatus] = mapped_column(
        SAEnum(PositionStatus, name="position_status_enum"),
        default=PositionStatus.OPEN,
        index=True,
    )
    entry_price: Mapped[float] = mapped_column(Float)
    current_price: Mapped[float | None] = mapped_column(Float)
    size: Mapped[float] = mapped_column(Float)  # shares
    notional_usd: Mapped[float] = mapped_column(Numeric(20, 6))
    realized_pnl: Mapped[float] = mapped_column(Numeric(20, 6), default=0)
    unrealized_pnl: Mapped[float] = mapped_column(Numeric(20, 6), default=0)
    opened_at: Mapped[datetime] = _ts_col(server_default=func.now())
    closed_at: Mapped[datetime | None] = _ts_col()
    updated_at: Mapped[datetime] = _ts_col(
        server_default=func.now(), onupdate=func.now()
    )

    executions: Mapped[list["Execution"]] = relationship(back_populates="position")


# ----------------------------------------------------------------- executions
class Execution(Base):
    __tablename__ = "executions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    time: Mapped[datetime] = _ts_col(server_default=func.now(), index=True)
    position_id: Mapped[int | None] = mapped_column(ForeignKey("positions.id"))
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id"))
    market_id: Mapped[str | None] = mapped_column(String(80), index=True)
    token_id: Mapped[str | None] = mapped_column(String(80))
    side: Mapped[Side] = mapped_column(SAEnum(Side, name="side_enum"))
    order_type: Mapped[OrderType] = mapped_column(
        SAEnum(OrderType, name="order_type_enum"), default=OrderType.LIMIT
    )
    mode: Mapped[ExecutionMode] = mapped_column(
        SAEnum(ExecutionMode, name="execution_mode_enum"), index=True
    )
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(ExecutionStatus, name="execution_status_enum"),
        default=ExecutionStatus.PENDING,
        index=True,
    )
    requested_price: Mapped[float | None] = mapped_column(Float)
    fill_price: Mapped[float | None] = mapped_column(Float)
    size: Mapped[float] = mapped_column(Float)
    notional_usd: Mapped[float] = mapped_column(Numeric(20, 6))
    slippage: Mapped[float | None] = mapped_column(Float)
    order_id: Mapped[str | None] = mapped_column(String(120), index=True)
    tx_hash: Mapped[str | None] = mapped_column(String(80))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts_col(server_default=func.now())
    updated_at: Mapped[datetime] = _ts_col(
        server_default=func.now(), onupdate=func.now()
    )

    position: Mapped["Position | None"] = relationship(back_populates="executions")


# Tables that should become TimescaleDB hypertables (table name -> time column).
HYPERTABLES: dict[str, str] = {
    "trades": "time",
    "orderbook_snapshots": "time",
}
