"""Signal detection package.

Each detector consumes collected data and produces a normalized
:class:`~app.schemas.SignalResult` with a ``score`` in ``[0, 1]``. The
:mod:`app.signals.opportunity_score` module fuses those scores into a single
weighted :class:`~app.schemas.OpportunityResult`.
"""

from __future__ import annotations

import abc

from app.schemas import SignalResult


class SignalDetector(abc.ABC):
    """Common interface for all signal detectors."""

    signal_name: str = "signal"

    @abc.abstractmethod
    async def evaluate(self, *args, **kwargs) -> SignalResult:
        """Evaluate the signal for a market token and return a result."""
