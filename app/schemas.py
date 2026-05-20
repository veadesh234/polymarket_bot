"""Pydantic schemas — the typed contracts passed between modules.

Collectors emit these (e.g. :class:`TradeEvent`, :class:`OrderbookSnapshotData`),
signal detectors consume them and emit :class:`SignalResult` /
:class:`OpportunityResult`, and the execution layer consumes
:class:`TradeCommand`. ORM models in :mod:`app.models` are the persistence
representation; these are the in-flight, validated representation.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models import Side, SignalType


class _Base(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- market data
class MarketData(_Base):
    condition_id: str
    slug: str | None = None
    question: str | None = None
    category: str | None = None
    tokens: list[dict] = Field(default_factory=list)
    active: bool = True
    closed: bool = False
    neg_risk: bool = False
    min_tick_size: float | None = None
    end_date: datetime | None = None


class TradeEvent(_Base):
    """A single observed CLOB fill."""

    time: datetime
    trade_id: str | None = None
    market_id: str | None = None
    token_id: str | None = None
    side: Side | None = None
    price: float
    size: float  # shares
    notional: float  # USD
    maker_address: str | None = None
    taker_address: str | None = None
    tx_hash: str | None = None


class OrderbookLevel(_Base):
    price: float
    size: float


class OrderbookSnapshotData(_Base):
    time: datetime
    market_id: str | None = None
    token_id: str | None = None
    bids: list[OrderbookLevel] = Field(default_factory=list)
    asks: list[OrderbookLevel] = Field(default_factory=list)
    best_bid: float | None = None
    best_ask: float | None = None
    mid_price: float | None = None
    micro_price: float | None = None
    spread: float | None = None
    bid_depth: float | None = None
    ask_depth: float | None = None
    imbalance: float | None = None


# --------------------------------------------------------------------- wallet
class WalletStats(_Base):
    address: str
    total_trades: int = 0
    win_rate: float | None = None
    avg_edge: float | None = None
    realized_pnl: float = 0.0
    sharpe: float | None = None
    smart_score: float | None = None
    is_smart: bool = False


# -------------------------------------------------------------------- signals
class SignalResult(_Base):
    """Normalized output of a single signal detector.

    ``score`` is the contribution in ``[0, 1]`` fed into the weighted opportunity
    score; ``value`` is the raw underlying measurement for auditing.
    """

    signal_type: SignalType
    token_id: str | None = None
    market_id: str | None = None
    side: Side | None = None
    value: float | None = None
    score: float = Field(0.0, ge=0.0, le=1.0)
    confidence: float = Field(1.0, ge=0.0, le=1.0)
    details: dict = Field(default_factory=dict)


class OpportunityResult(_Base):
    """Aggregated, weighted opportunity assessment for one market token."""

    market_id: str | None = None
    token_id: str | None = None
    side: Side | None = None
    score: float = Field(0.0, ge=0.0, le=1.0)
    fair_value: float | None = None
    market_price: float | None = None
    edge: float | None = None
    components: dict[str, float] = Field(default_factory=dict)
    signals: list[SignalResult] = Field(default_factory=list)


# ------------------------------------------------------------------ execution
class TradeCommand(_Base):
    """An instruction to the execution layer (manual or auto-originated)."""

    market_id: str
    token_id: str
    side: Side
    size_usd: float
    limit_price: float | None = None
    reference_price: float | None = None  # price quoted at alert time
    alert_id: int | None = None


class ExecutionResult(_Base):
    success: bool
    status: str
    order_id: str | None = None
    tx_hash: str | None = None
    fill_price: float | None = None
    filled_size: float | None = None
    slippage: float | None = None
    error: str | None = None


class RiskDecision(_Base):
    """Result of a pre-trade risk check."""

    approved: bool
    size_usd: float = 0.0
    reason: str | None = None
    kelly_fraction: float | None = None
    capped_by: str | None = None
