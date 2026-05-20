"""Dual-timeframe momentum detector.

Maintains a rolling per-token buffer of recent trade prices (fed by the trade
stream) and evaluates two tracks:

* **Fast** (breaking news): price move over ``momentum_fast_window_sec``.
* **Slow** (narrative shift): price move over ``momentum_slow_window_sec``.

A track fires when the absolute price move clears ``momentum_price_move`` *and*
the window's traded volume exceeds ``momentum_volume_multiple`` x the pre-window
baseline rate — this volume gate rejects thin, illiquid blips. The stronger
firing track sets the score (saturating at ``momentum_full_move_multiple`` x the
move threshold) and side (BUY if price rose, SELL if it fell).

:func:`evaluate_momentum` is pure and unit-tested.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from app.config import Settings, get_settings
from app.models import Side, SignalType
from app.schemas import SignalResult, TradeEvent
from app.signals import SignalDetector
from app.utils import clamp

_RATIO_CAP = 999.0


class PricePoint(NamedTuple):
    time: datetime
    price: float
    size: float


def _price_at_or_before(points: list[PricePoint], t: datetime) -> float:
    """Last price at or before ``t`` (falls back to the earliest price)."""
    ref = points[0].price
    for p in points:
        if p.time <= t:
            ref = p.price
        else:
            break
    return ref


def _volume_in(points: list[PricePoint], start: datetime, end: datetime) -> float:
    return sum(p.size for p in points if start < p.time <= end)


def _track(
    points: list[PricePoint],
    now: datetime,
    window_sec: int,
    move_threshold: float,
    volume_multiple: float,
) -> tuple[float, float, bool]:
    """Return ``(move, volume_ratio, triggered)`` for a single timeframe."""
    cutoff = now - timedelta(seconds=window_sec)
    price_now = points[-1].price
    move = price_now - _price_at_or_before(points, cutoff)

    window_vol = _volume_in(points, cutoff, now)
    earliest = points[0].time
    pre_dur = (cutoff - earliest).total_seconds()
    pre_vol = _volume_in(points, earliest - timedelta(seconds=1), cutoff)
    if pre_dur > 0 and pre_vol > 0:
        expected = (pre_vol / pre_dur) * window_sec
        volume_ratio = min(window_vol / expected, _RATIO_CAP) if expected > 0 else _RATIO_CAP
    else:
        volume_ratio = _RATIO_CAP if window_vol > 0 else 0.0

    triggered = abs(move) >= move_threshold and volume_ratio >= volume_multiple
    return move, volume_ratio, triggered


def evaluate_momentum(
    points: list[PricePoint],
    settings: Settings,
    now: datetime | None = None,
    token_id: str | None = None,
    market_id: str | None = None,
) -> SignalResult:
    """Evaluate dual-timeframe momentum over a price buffer (pure)."""
    now = now or datetime.now(timezone.utc)
    zero = SignalResult(
        signal_type=SignalType.MOMENTUM,
        token_id=token_id,
        market_id=market_id,
        score=0.0,
        confidence=0.0,
    )
    if len(points) < 2:
        return zero

    thr = settings.momentum_price_move
    mult = settings.momentum_volume_multiple
    f_move, f_ratio, f_trig = _track(
        points, now, settings.momentum_fast_window_sec, thr, mult
    )
    s_move, s_ratio, s_trig = _track(
        points, now, settings.momentum_slow_window_sec, thr, mult
    )

    details = {
        "fast": {"move": round(f_move, 5), "vol_ratio": round(f_ratio, 3), "triggered": f_trig},
        "slow": {"move": round(s_move, 5), "vol_ratio": round(s_ratio, 3), "triggered": s_trig},
    }

    candidates: list[tuple[float, float, str]] = []
    if f_trig:
        candidates.append((f_move, f_ratio, "fast"))
    if s_trig:
        candidates.append((s_move, s_ratio, "slow"))
    if not candidates:
        return zero.model_copy(update={"details": details})

    # Use the track with the largest absolute move.
    move, ratio, track = max(candidates, key=lambda c: abs(c[0]))
    # Linear ramp: |move| == thr -> 0.5, |move| >= full_move -> 1.0.
    full_move = thr * settings.momentum_full_move_multiple
    span = max(full_move - thr, 1e-9)
    score = clamp(0.5 + 0.5 * (abs(move) - thr) / span, 0.0, 1.0)
    side = Side.BUY if move > 0 else Side.SELL

    return SignalResult(
        signal_type=SignalType.MOMENTUM,
        token_id=token_id,
        market_id=market_id,
        side=side,
        value=move,
        score=score,
        confidence=clamp(ratio / (2.0 * mult), 0.0, 1.0),
        details={**details, "track": track},
    )


class MomentumDetector(SignalDetector):
    signal_name = "momentum"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._buffers: dict[str, deque[PricePoint]] = {}

    def ingest(self, trade: TradeEvent) -> None:
        """Append a trade to its token buffer, trimming stale points."""
        if trade.token_id is None:
            return
        buf = self._buffers.setdefault(trade.token_id, deque(maxlen=5_000))
        buf.append(PricePoint(trade.time, trade.price, trade.size))
        self._trim(buf, trade.time)

    def _trim(self, buf: deque[PricePoint], now: datetime) -> None:
        # Keep a little more than the slow window for baseline computation.
        horizon = now - timedelta(seconds=self.settings.momentum_slow_window_sec * 2)
        while buf and buf[0].time < horizon:
            buf.popleft()

    async def on_trade(self, trade: TradeEvent) -> None:
        """Trade-stream callback: keep the momentum buffers warm."""
        self.ingest(trade)

    async def evaluate(self, token_id: str) -> SignalResult:  # type: ignore[override]
        buf = self._buffers.get(token_id)
        points = list(buf) if buf else []
        return evaluate_momentum(points, self.settings, token_id=token_id)
