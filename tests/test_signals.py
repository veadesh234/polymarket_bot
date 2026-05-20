from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.models import Side, SignalType
from app.schemas import OrderbookSnapshotData, TradeEvent, WalletStats
from app.signals.momentum_detector import PricePoint, evaluate_momentum
from app.signals.orderbook_imbalance import OrderbookImbalanceDetector
from app.signals.smart_wallet_score import SmartWalletScorer
from app.signals.whale_detector import WhaleDetector


def _settings() -> Settings:
    return Settings(_env_file=None)


def _trade(notional, size=1.0, side=Side.BUY):
    price = notional / size if size else 0.0
    return TradeEvent(
        time=datetime.now(timezone.utc),
        token_id="111",
        market_id="0xc",
        side=side,
        price=min(price, 1.0),
        size=size,
        notional=notional,
    )


# ------------------------------------------------------------------- whale
@pytest.mark.asyncio
async def test_whale_triggers_and_scales():
    det = WhaleDetector(settings=_settings())
    # notional == threshold (10k) -> ratio 1.0 -> score 0.5
    r = await det.evaluate(_trade(10_000, size=100_000))
    assert r.signal_type == SignalType.WHALE
    assert math.isclose(r.score, 0.5, rel_tol=1e-9)
    assert r.side == Side.BUY
    # 1.5x threshold -> score 0.75
    r2 = await det.evaluate(_trade(15_000, size=100_000))
    assert math.isclose(r2.score, 0.75, rel_tol=1e-9)


@pytest.mark.asyncio
async def test_whale_share_trigger_and_below_threshold():
    det = WhaleDetector(settings=_settings())
    # huge share count, tiny notional -> triggered via share ratio (2x -> 1.0)
    big = await det.evaluate(_trade(100, size=200_000))
    assert big.score == 1.0
    # below both thresholds -> not triggered
    small = await det.evaluate(_trade(500, size=50))
    assert small.score == 0.0
    assert small.side is None
    assert small.confidence == 0.0


# ---------------------------------------------------------------- momentum
def _series(now):
    return [
        PricePoint(now - timedelta(seconds=300), 0.50, 1.0),
        PricePoint(now - timedelta(seconds=240), 0.50, 1.0),
        PricePoint(now - timedelta(seconds=180), 0.50, 1.0),
        PricePoint(now - timedelta(seconds=110), 0.50, 1.0),
        PricePoint(now - timedelta(seconds=10), 0.57, 500.0),
    ]


@pytest.mark.asyncio
async def test_momentum_fires_on_burst():
    s = _settings()
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    res = evaluate_momentum(_series(now), s, now=now, token_id="111")
    assert res.side == Side.BUY
    # move 0.07, thr 0.045, full_move 0.09 -> 0.5 + 0.5*(0.025/0.045)
    assert math.isclose(res.score, 0.5 + 0.5 * (0.025 / 0.045), rel_tol=1e-9)
    assert res.score > 0.5


@pytest.mark.asyncio
async def test_momentum_no_signal_when_flat():
    s = _settings()
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    flat = [
        PricePoint(now - timedelta(seconds=300), 0.50, 1.0),
        PricePoint(now - timedelta(seconds=10), 0.505, 1.0),  # +0.005 < threshold
    ]
    res = evaluate_momentum(flat, s, now=now)
    assert res.score == 0.0
    assert res.side is None


@pytest.mark.asyncio
async def test_momentum_downward_is_sell():
    s = _settings()
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    series = [
        PricePoint(now - timedelta(seconds=300), 0.60, 1.0),
        PricePoint(now - timedelta(seconds=180), 0.60, 1.0),
        PricePoint(now - timedelta(seconds=10), 0.52, 500.0),  # -0.08
    ]
    res = evaluate_momentum(series, s, now=now)
    assert res.side == Side.SELL


# -------------------------------------------------------------- orderbook
@pytest.mark.asyncio
async def test_orderbook_imbalance_buy():
    det = OrderbookImbalanceDetector(settings=_settings())
    snap = OrderbookSnapshotData(
        time=datetime.now(timezone.utc),
        token_id="111",
        imbalance=0.4,
        bid_depth=400.0,
        ask_depth=200.0,
    )
    r = await det.evaluate(snap)
    assert r.side == Side.BUY
    assert math.isclose(r.score, 0.4, rel_tol=1e-9)
    assert r.confidence == 1.0  # 600 depth >= 500 min liquidity


@pytest.mark.asyncio
async def test_orderbook_imbalance_sell_and_flat():
    det = OrderbookImbalanceDetector(settings=_settings())
    sell = await det.evaluate(
        OrderbookSnapshotData(
            time=datetime.now(timezone.utc), imbalance=-0.3, bid_depth=100, ask_depth=300
        )
    )
    assert sell.side == Side.SELL and math.isclose(sell.score, 0.3, rel_tol=1e-9)
    flat = await det.evaluate(
        OrderbookSnapshotData(time=datetime.now(timezone.utc), imbalance=0.0)
    )
    assert flat.side is None and flat.score == 0.0


# ------------------------------------------------------------ smart wallet
@pytest.mark.asyncio
async def test_smart_wallet_signal():
    det = SmartWalletScorer(settings=_settings())
    smart = await det.evaluate(
        WalletStats(address="0xW", smart_score=0.8, is_smart=True), side=Side.BUY
    )
    assert math.isclose(smart.score, 0.8, rel_tol=1e-9)
    assert smart.confidence == 1.0
    assert smart.side == Side.BUY

    weak = await det.evaluate(
        WalletStats(address="0xW", smart_score=0.8, is_smart=False), side=Side.SELL
    )
    assert weak.confidence == 0.4
