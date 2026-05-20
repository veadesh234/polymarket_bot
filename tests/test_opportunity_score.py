from __future__ import annotations

import math

from app.config import Settings
from app.models import Side, SignalType
from app.schemas import SignalResult
from app.signals.opportunity_score import OpportunityScorer


def _scorer() -> OpportunityScorer:
    return OpportunityScorer(settings=Settings(_env_file=None))


def test_weighted_sum_and_side():
    scorer = _scorer()
    signals = [
        SignalResult(signal_type=SignalType.WHALE, score=1.0, side=Side.BUY),
        SignalResult(signal_type=SignalType.MOMENTUM, score=1.0, side=Side.BUY),
    ]
    result = scorer.score(signals, market_price=0.5, fair_value=0.7)
    # 0.30 (whale) + 0.20 (momentum) = 0.50
    assert math.isclose(result.score, 0.50, rel_tol=1e-9)
    assert result.side == Side.BUY
    assert math.isclose(result.edge, 0.2, rel_tol=1e-9)
    assert result.components["whale"] == 0.30
    assert result.components["momentum"] == 0.20


def test_all_signals_full_score_is_one():
    scorer = _scorer()
    signals = [
        SignalResult(signal_type=t, score=1.0, side=Side.SELL)
        for t in (
            SignalType.WHALE,
            SignalType.SMART_WALLET,
            SignalType.MOMENTUM,
            SignalType.ORDERBOOK,
            SignalType.FAIR_VALUE,
        )
    ]
    result = scorer.score(signals)
    assert math.isclose(result.score, 1.0, rel_tol=1e-9)
    assert result.side == Side.SELL


def test_strongest_per_type_wins():
    scorer = _scorer()
    signals = [
        SignalResult(signal_type=SignalType.WHALE, score=0.2, side=Side.BUY),
        SignalResult(signal_type=SignalType.WHALE, score=0.9, side=Side.SELL),
    ]
    result = scorer.score(signals)
    # Strongest whale (0.9, SELL) is used: 0.30 * 0.9 = 0.27
    assert math.isclose(result.score, 0.27, rel_tol=1e-9)
    assert result.side == Side.SELL


def test_alert_and_auto_execute_gates():
    scorer = _scorer()
    high = scorer.score(
        [SignalResult(signal_type=SignalType.WHALE, score=1.0, side=Side.BUY)]
    )
    # whale alone = 0.30, below default alert threshold 0.60
    assert scorer.should_alert(high) is False
    # auto-execute disabled by default
    assert scorer.should_auto_execute(high) is False
