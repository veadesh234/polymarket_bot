from __future__ import annotations

import math

import pytest

from app.signals.fair_value_model import (
    FairValueEstimate,
    FairValueModel,
    FairValueSource,
)


class _FixedSource(FairValueSource):
    def __init__(self, name: str, prob: float, conf: float, weight: float = 1.0):
        self.name = name
        self.weight = weight
        self._prob = prob
        self._conf = conf

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        return FairValueEstimate(
            probability=self._prob, confidence=self._conf, source=self.name
        )


class _NoOpinionSource(FairValueSource):
    name = "noop"

    async def estimate(self, token_id: str) -> FairValueEstimate | None:
        return None


@pytest.mark.asyncio
async def test_default_sources_not_implemented_yield_none():
    # The baseline sources raise NotImplementedError in Phase 1; ensemble skips them.
    model = FairValueModel()
    assert await model.estimate("tok") is None


@pytest.mark.asyncio
async def test_single_registered_source():
    model = FairValueModel(sources=[_FixedSource("a", 0.7, 1.0)])
    est = await model.estimate("tok")
    assert est is not None
    assert math.isclose(est.probability, 0.7, rel_tol=1e-9)


@pytest.mark.asyncio
async def test_confidence_weighted_combination():
    # weights = confidence * source.weight
    # a: 0.8 prob, conf 1.0, weight 1.0 -> w=1.0
    # b: 0.4 prob, conf 0.5, weight 1.0 -> w=0.5
    # combined = (0.8*1.0 + 0.4*0.5) / 1.5 = 1.0/1.5 = 0.6667
    model = FairValueModel(
        sources=[_FixedSource("a", 0.8, 1.0), _FixedSource("b", 0.4, 0.5)]
    )
    est = await model.estimate("tok")
    assert est is not None
    assert math.isclose(est.probability, 2 / 3, rel_tol=1e-6)


@pytest.mark.asyncio
async def test_none_sources_skipped():
    model = FairValueModel(sources=[_NoOpinionSource(), _FixedSource("a", 0.55, 1.0)])
    est = await model.estimate("tok")
    assert est is not None
    assert math.isclose(est.probability, 0.55, rel_tol=1e-9)


def test_register_appends_source():
    model = FairValueModel(sources=[])
    model.register(_FixedSource("x", 0.5, 1.0))
    assert len(model._sources) == 1
