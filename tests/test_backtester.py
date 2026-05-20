from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from app.backtesting.backtester import (
    Backtester,
    BacktestTrade,
    compute_metrics,
    max_drawdown,
    settle_pnl,
)
from app.config import Settings
from app.models import Side
from app.schemas import TradeEvent

BASE = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


# ----------------------------------------------------------------- pure math
def test_settle_pnl():
    assert settle_pnl(Side.BUY, 0.4, 1.0, 100) == pytest.approx(60.0)
    assert settle_pnl(Side.SELL, 0.6, 0.0, 100) == pytest.approx(60.0)
    assert settle_pnl(Side.BUY, 0.7, 0.0, 100) == pytest.approx(-70.0)


def test_max_drawdown():
    # cumulative: 10, 5, -5, 15 ; peak 10 -> trough -5 => drawdown 15
    assert max_drawdown([10, -5, -10, 20]) == pytest.approx(15.0)
    assert max_drawdown([5, 5, 5]) == 0.0


def _bt(pnl, size=100.0, side=Side.BUY):
    return BacktestTrade(
        time=BASE,
        token_id="T",
        side=side,
        entry_price=0.5,
        size_usd=size,
        shares=size / 0.5,
        score=0.7,
        final_price=1.0 if pnl > 0 else 0.0,
        pnl=pnl,
    )


def test_compute_metrics():
    res = compute_metrics([_bt(10), _bt(-5), _bt(20)])
    assert res.num_trades == 3
    assert res.wins == 2 and res.losses == 1
    assert math.isclose(res.win_rate, 2 / 3, rel_tol=1e-9)
    assert math.isclose(res.total_pnl, 25.0, rel_tol=1e-9)
    assert math.isclose(res.total_invested, 300.0, rel_tol=1e-9)
    assert math.isclose(res.roi, 25.0 / 300.0, rel_tol=1e-9)
    assert res.sharpe is not None


def test_compute_metrics_empty():
    res = compute_metrics([])
    assert res.num_trades == 0
    assert res.win_rate is None


# --------------------------------------------------------------- replay
def _tr(token, t_offset, price, size, side=Side.BUY, wallet="0xW"):
    return TradeEvent(
        time=BASE + timedelta(seconds=t_offset),
        token_id=token,
        market_id="0xc",
        side=side,
        price=price,
        size=size,
        notional=price * size,
        taker_address=wallet,
    )


def _bt_settings(**over):
    base = dict(
        _env_file=None,
        alert_score_threshold=0.2,
        fair_value_min_trades=3,
        ewma_halflife_sec=600.0,
        alert_cooldown_sec=0,
    )
    base.update(over)
    return Settings(**base)


@pytest.mark.asyncio
async def test_run_enters_and_wins():
    trades = [
        _tr("T1", 0, 0.50, 10),
        _tr("T1", 10, 0.50, 10),
        _tr("T1", 20, 0.50, 10),
        # whale BUY below the running average -> positive edge, YES resolves
        _tr("T1", 30, 0.45, 100_000),
    ]
    bt = Backtester(_bt_settings())
    res = await bt.run(trades, resolutions={"T1": 1.0})
    assert res.num_trades == 1
    assert res.trades[0].side == Side.BUY
    assert res.wins == 1
    assert res.win_rate == 1.0
    assert res.total_pnl > 0


@pytest.mark.asyncio
async def test_run_no_trades_below_threshold():
    # Small, flat trades never clear the default alert threshold.
    trades = [_tr("T2", i * 10, 0.50, 5) for i in range(5)]
    bt = Backtester(Settings(_env_file=None))  # default 0.60 threshold
    res = await bt.run(trades, resolutions={"T2": 1.0})
    assert res.num_trades == 0


@pytest.mark.asyncio
async def test_run_unsettled_when_no_resolution():
    trades = [
        _tr("T3", 0, 0.50, 10),
        _tr("T3", 10, 0.50, 10),
        _tr("T3", 20, 0.50, 10),
        _tr("T3", 30, 0.45, 100_000),
    ]
    bt = Backtester(_bt_settings())
    res = await bt.run(trades, resolutions={})  # no outcome -> nothing settled
    assert res.num_trades == 0
