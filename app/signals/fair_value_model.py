"""Fair-value (fair-probability) estimation model.

The model is a **pluggable ensemble** of :class:`FairValueSource` objects, each
producing an independent probability estimate that is combined by
confidence-weighted average. This is the extensibility seam the spec calls for:
the two baseline sources ship now (EWMA trade momentum, order-book micro-price),
and external feeds (polling APIs, news NLP, etc.) drop in later by implementing
:class:`FairValueSource` and registering via :meth:`FairValueModel.register`.

Only the plumbing is concrete in Phase 1; the numeric estimators land in Phase 3.
"""

from __future__ import annotations

import abc
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import get_settings
from app.database import session_scope
from app.logger import get_logger
from app.models import OrderbookSnapshot, Trade
from app.utils import clamp

log = get_logger("fair_value")


def ewma_probability(
    points: list[tuple[datetime, float]],
    halflife_sec: float,
    now: datetime | None = None,
) -> float | None:
    """Exponentially-weighted mean of recent prices (most recent weighted most).

    Each point's weight is ``0.5 ** (age_seconds / halflife_sec)``. Returns
    ``None`` for an empty input.
    """
    if not points:
        return None
    now = now or datetime.now(timezone.utc)
    num = 0.0
    den = 0.0
    for t, price in points:
        age = (now - t).total_seconds()
        weight = 0.5 ** (max(age, 0.0) / halflife_sec)
        num += weight * price
        den += weight
    if den <= 0:
        return None
    return num / den


class FairValueEstimate(BaseModel):
    """A single source's probability estimate for a token."""

    probability: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(1.0, ge=0.0, le=1.0)
    source: str


class FairValueSource(abc.ABC):
    """Interface every fair-value contributor must implement.

    Implement :meth:`estimate` and set :attr:`name`/:attr:`weight`. Return
    ``None`` when the source has no opinion (e.g. insufficient data) so it is
    skipped in the ensemble rather than dragging the estimate toward 0.5.
    """

    name: str = "source"
    weight: float = 1.0

    @abc.abstractmethod
    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        """Return this source's probability estimate for ``token_id``."""


# --------------------------------------------------------- baseline sources
class EWMATradeMomentumSource(FairValueSource):
    """Exponentially-weighted moving average of recent CLOB trade prices."""

    name = "ewma_momentum"

    def __init__(self, weight: float = 0.5) -> None:
        self.weight = weight
        self.settings = get_settings()
        self.halflife_sec = self.settings.ewma_halflife_sec

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        s = self.settings
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=s.fair_value_trade_lookback_sec)
        async with session_scope() as session:
            result = await session.execute(
                select(Trade.time, Trade.price)
                .where(Trade.token_id == token_id, Trade.time >= cutoff)
                .order_by(Trade.time)
            )
            points = [(t, float(p)) for t, p in result.all()]

        if len(points) < s.fair_value_min_trades:
            return None
        prob = ewma_probability(points, self.halflife_sec, now)
        if prob is None:
            return None
        confidence = clamp(len(points) / (2.0 * s.fair_value_min_trades), 0.0, 1.0)
        return FairValueEstimate(
            probability=clamp(prob, 0.0, 1.0), confidence=confidence, source=self.name
        )


class MicroPriceSource(FairValueSource):
    """Volume-weighted mid-price (micro-price) from the live order book."""

    name = "micro_price"

    def __init__(self, weight: float = 0.5) -> None:
        self.weight = weight
        self.settings = get_settings()

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        async with session_scope() as session:
            result = await session.execute(
                select(OrderbookSnapshot)
                .where(OrderbookSnapshot.token_id == token_id)
                .order_by(OrderbookSnapshot.time.desc())
                .limit(1)
            )
            snap = result.scalars().first()

        if snap is None or snap.micro_price is None:
            return None
        total_depth = (snap.bid_depth or 0.0) + (snap.ask_depth or 0.0)
        confidence = clamp(total_depth / self.settings.min_liquidity_usd, 0.0, 1.0)
        return FairValueEstimate(
            probability=clamp(float(snap.micro_price), 0.0, 1.0),
            confidence=confidence,
            source=self.name,
        )


# ------------------------------------------- external feed seams (empty)
class ExternalFeedSource(FairValueSource):
    """Plug-in seam for an external polling API (odds aggregators, etc.)."""

    name = "external_feed"

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        # Intentionally empty: implement when an external feed is wired up.
        return None


class NewsNLPSource(FairValueSource):
    """Plug-in seam for a news/NLP-derived probability signal."""

    name = "news_nlp"

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        # Intentionally empty: implement when an NLP pipeline is wired up.
        return None


# -------------------------------------------------------------- the model
class FairValueModel:
    """Confidence-weighted ensemble of fair-value sources."""

    def __init__(self, sources: list[FairValueSource] | None = None) -> None:
        # `is None` (not truthiness) so an explicit empty list means "no sources".
        if sources is None:
            sources = [EWMATradeMomentumSource(), MicroPriceSource()]
        self._sources: list[FairValueSource] = sources

    def register(self, source: FairValueSource) -> None:
        """Add a new fair-value source to the ensemble."""
        self._sources.append(source)
        log.info("Registered fair-value source: {}", source.name)

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        """Combine all sources into one probability via confidence x weight.

        Sources returning ``None`` are skipped. Returns ``None`` if no source
        produced an estimate.
        """
        estimates: list[FairValueEstimate] = []
        for src in self._sources:
            try:
                est = await src.estimate(token_id)
            except Exception as exc:  # noqa: BLE001 - one bad source must not break the ensemble
                log.warning("fair-value source {} failed: {}", src.name, exc)
                continue
            if est is not None:
                estimates.append(est)

        if not estimates:
            return None

        weights = [
            e.confidence * self._weight_for(e.source) for e in estimates
        ]
        total = sum(weights)
        if total <= 0:
            return None
        prob = sum(e.probability * w for e, w in zip(estimates, weights)) / total
        confidence = sum(e.confidence for e in estimates) / len(estimates)
        return FairValueEstimate(
            probability=prob, confidence=confidence, source="ensemble"
        )

    def _weight_for(self, source_name: str) -> float:
        for s in self._sources:
            if s.name == source_name:
                return s.weight
        return 1.0
