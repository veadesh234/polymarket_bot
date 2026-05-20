"""Shared helpers: time, money/share math, and the Kelly criterion.

Kept dependency-light (stdlib only) so any module can import it without pulling
in heavy quant libraries.
"""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Timezone-aware current UTC timestamp."""
    return datetime.now(timezone.utc)


def clamp(value: float, low: float, high: float) -> float:
    """Clamp ``value`` to the closed interval ``[low, high]``."""
    return max(low, min(high, value))


def kelly_fraction(p: float, c: float) -> float:
    r"""Optimal bankroll fraction for a binary prediction-market wager.

    For a market share that pays \$1 on resolution YES and costs ``c`` now, with
    model fair probability ``p`` of YES, the full-Kelly fraction is::

        f* = (p - c) / (1 - c)

    This is the standard Kelly result for a binary outcome priced at ``c``
    (net odds ``b = (1 - c) / c``). A non-positive result means there is no
    positive expected edge, so we return ``0.0`` (do not bet).

    Parameters
    ----------
    p:
        Model fair probability of the YES outcome, in ``(0, 1)``.
    c:
        Current market price of the YES share, in ``(0, 1)``.

    Returns
    -------
    float
        Full-Kelly fraction of bankroll in ``[0, 1]``. Callers should apply a
        fractional-Kelly multiplier and per-trade caps (see ``risk_manager``).
    """
    if not 0.0 < c < 1.0:
        raise ValueError(f"market price c must be in (0, 1); got {c}")
    if not 0.0 <= p <= 1.0:
        raise ValueError(f"probability p must be in [0, 1]; got {p}")
    edge = p - c
    if edge <= 0:
        return 0.0
    return clamp(edge / (1.0 - c), 0.0, 1.0)


def bps(value: float) -> float:
    """Convert a fractional value (e.g. 0.02) to basis points (200.0)."""
    return value * 10_000.0


def pct_change(old: float, new: float) -> float:
    """Signed fractional change from ``old`` to ``new`` (0.05 == +5%)."""
    if old == 0:
        return 0.0
    return (new - old) / old


def price_move(old: float, new: float) -> float:
    """Absolute price move in probability points (0.05 == 5 percentage points).

    Polymarket prices already live in ``[0, 1]`` probability space, so a raw
    difference is the natural "percentage point" move used by the momentum logic.
    """
    return abs(new - old)
