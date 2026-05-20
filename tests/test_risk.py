from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.execution.position_manager import unrealized_pnl
from app.execution.risk_manager import RiskManager, check_risk_gates
from app.models import Side
from app.schemas import OpportunityResult

NOW = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _gate(**over):
    base = dict(
        kill_switch=False,
        in_cooldown=False,
        open_count=0,
        max_concurrent=10,
        daily_loss=0.0,
        max_daily_loss=1000.0,
        liquidity=None,
        min_liquidity=500.0,
        is_auto=False,
        auto_allowed=True,
    )
    base.update(over)
    return check_risk_gates(**base)


# --------------------------------------------------------------- gate logic
def test_gates_pass():
    assert _gate() == (True, None)


def test_gates_block():
    assert _gate(kill_switch=True)[0] is False
    assert _gate(in_cooldown=True)[0] is False
    assert _gate(open_count=10, max_concurrent=10)[0] is False
    assert _gate(daily_loss=1000, max_daily_loss=1000)[0] is False
    assert _gate(liquidity=100, min_liquidity=500)[0] is False
    assert _gate(is_auto=True, auto_allowed=False)[0] is False


def test_gate_auto_allowed_passes():
    ok, reason = _gate(is_auto=True, auto_allowed=True)
    assert ok is True and reason is None


# ----------------------------------------------------- auto-exec breaker
def _auto_settings(**over):
    base = dict(_env_file=None, auto_execute_enabled=True, wallet_private_key="0x")
    base.update(over)
    return Settings(**base)


def test_auto_allowed_default():
    rm = RiskManager(_auto_settings())
    assert rm.auto_execute_allowed(NOW) is True


def test_auto_disabled_when_setting_off():
    rm = RiskManager(Settings(_env_file=None, auto_execute_enabled=False))
    assert rm.auto_execute_allowed(NOW) is False


def test_auto_frequency_cap():
    rm = RiskManager(_auto_settings(auto_execute_max_trades_per_day=3))
    for _ in range(3):
        rm.record_auto_execution(NOW)
    assert rm.auto_execute_allowed(NOW) is False


def test_auto_daily_loss_trips_breaker():
    rm = RiskManager(_auto_settings(auto_execute_max_daily_loss_usd=300))
    rm.record_pnl(-301.0, is_auto=True, now=NOW)
    assert rm._auto_breaker_tripped is True
    assert rm.auto_execute_allowed(NOW) is False


def test_daily_counters_roll_over():
    rm = RiskManager(_auto_settings(auto_execute_max_trades_per_day=1))
    rm.record_auto_execution(NOW)
    assert rm.auto_execute_allowed(NOW) is False
    tomorrow = NOW + timedelta(days=1)
    assert rm.auto_execute_allowed(tomorrow) is True


def test_cooldown_after_loss():
    rm = RiskManager(Settings(_env_file=None, loss_cooldown_sec=600))
    rm.record_pnl(-5.0, is_auto=False, now=NOW)
    assert rm.in_cooldown(NOW + timedelta(seconds=100)) is True
    assert rm.in_cooldown(NOW + timedelta(seconds=700)) is False


# ----------------------------------------------------------- evaluate
def _opp(side=Side.BUY, fair=0.7, price=0.5):
    return OpportunityResult(
        market_id="0xc", token_id="111", side=side, score=0.9,
        fair_value=fair, market_price=price, edge=fair - price,
    )


@pytest.mark.asyncio
async def test_evaluate_approves_with_no_positions():
    rm = RiskManager(Settings(_env_file=None))  # position_manager=None -> 0 state
    d = await rm.evaluate(_opp(), is_auto=False, now=NOW)
    assert d.approved is True and d.size_usd > 0


@pytest.mark.asyncio
async def test_evaluate_blocks_on_cooldown():
    rm = RiskManager(Settings(_env_file=None, loss_cooldown_sec=600))
    rm.record_pnl(-1.0, is_auto=False, now=NOW)
    d = await rm.evaluate(_opp(), is_auto=False, now=NOW + timedelta(seconds=60))
    assert d.approved is False
    assert "cooldown" in d.reason


@pytest.mark.asyncio
async def test_evaluate_blocks_auto_when_breaker_tripped():
    rm = RiskManager(_auto_settings())
    rm._day = NOW.date()  # align day so the test's fixed NOW doesn't roll it
    rm.trip_auto_breaker()
    d = await rm.evaluate(_opp(), is_auto=True, now=NOW)
    assert d.approved is False
    assert "circuit breaker" in d.reason


# ----------------------------------------------------------- position pnl
def test_unrealized_pnl():
    assert unrealized_pnl(Side.BUY, 0.4, 0.6, 100) == pytest.approx(20.0)
    assert unrealized_pnl(Side.SELL, 0.6, 0.4, 100) == pytest.approx(20.0)
