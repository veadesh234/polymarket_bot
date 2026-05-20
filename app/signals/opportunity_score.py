"""Opportunity scoring — weighted fusion of individual signal scores.

Combines the per-signal :class:`~app.schemas.SignalResult` scores into a single
:class:`~app.schemas.OpportunityResult` using the configured weights::

    score = 0.30*whale + 0.25*smart_wallet + 0.20*momentum
          + 0.15*orderbook + 0.10*fair_value

Weights come from :class:`~app.config.Settings` and are validated to sum to 1.0,
so the resulting score is itself bounded in ``[0, 1]``. Unlike the detectors,
this is pure deterministic logic and is implemented (and tested) in Phase 1.
"""

from __future__ import annotations

from collections import defaultdict

from app.config import Settings, get_settings
from app.models import SignalType
from app.schemas import OpportunityResult, SignalResult

# Maps each signal type to its weight key in ``Settings.score_weights``.
_WEIGHT_KEY: dict[SignalType, str] = {
    SignalType.WHALE: "whale",
    SignalType.SMART_WALLET: "smart_wallet",
    SignalType.MOMENTUM: "momentum",
    SignalType.ORDERBOOK: "orderbook",
    SignalType.FAIR_VALUE: "fair_value",
}


class OpportunityScorer:
    """Fuse signal results into a single weighted opportunity score."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def score(
        self,
        signals: list[SignalResult],
        market_price: float | None = None,
        fair_value: float | None = None,
        market_id: str | None = None,
        token_id: str | None = None,
    ) -> OpportunityResult:
        """Compute the weighted opportunity score.

        If multiple signals of the same type are supplied, the strongest
        (highest score) is used. The recommended ``side`` is the one with the
        greatest total weighted contribution.
        """
        weights = self.settings.score_weights

        # Keep the strongest signal per type.
        strongest: dict[SignalType, SignalResult] = {}
        for sig in signals:
            cur = strongest.get(sig.signal_type)
            if cur is None or sig.score > cur.score:
                strongest[sig.signal_type] = sig

        components: dict[str, float] = {}
        side_weight: dict[str, float] = defaultdict(float)
        total = 0.0
        for sig_type, sig in strongest.items():
            key = _WEIGHT_KEY.get(sig_type)
            if key is None:
                continue
            contribution = weights[key] * sig.score
            components[key] = contribution
            total += contribution
            if sig.side is not None:
                side_weight[sig.side.value] += contribution

        side = None
        if side_weight:
            from app.models import Side

            side = Side(max(side_weight, key=side_weight.__getitem__))

        edge = None
        if fair_value is not None and market_price is not None:
            edge = fair_value - market_price

        # Resolve the token/market id from inputs or the signals themselves.
        token_id = token_id or next(
            (s.token_id for s in signals if s.token_id), None
        )
        market_id = market_id or next(
            (s.market_id for s in signals if s.market_id), None
        )

        return OpportunityResult(
            market_id=market_id,
            token_id=token_id,
            side=side,
            score=round(total, 6),
            fair_value=fair_value,
            market_price=market_price,
            edge=edge,
            components=components,
            signals=signals,
        )

    def should_alert(self, result: OpportunityResult) -> bool:
        return result.score >= self.settings.alert_score_threshold

    def should_auto_execute(self, result: OpportunityResult) -> bool:
        s = self.settings
        return (
            s.auto_execute_enabled
            and not s.kill_switch
            and result.score >= s.auto_execute_threshold
        )
