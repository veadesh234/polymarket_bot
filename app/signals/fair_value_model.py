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

from pydantic import BaseModel, Field

from app.config import get_settings
from app.logger import get_logger

log = get_logger("fair_value")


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
        self.halflife_sec = get_settings().ewma_halflife_sec

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        raise NotImplementedError("EWMA source is implemented in Phase 3")


class MicroPriceSource(FairValueSource):
    """Volume-weighted mid-price (micro-price) from the live order book."""

    name = "micro_price"

    def __init__(self, weight: float = 0.5) -> None:
        self.weight = weight

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        raise NotImplementedError("Micro-price source is implemented in Phase 3")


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
            except NotImplementedError:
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
