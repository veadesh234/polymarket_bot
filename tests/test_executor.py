from __future__ import annotations

import math

import pytest

from app.config import Settings
from app.models import Side
from app.schemas import TradeCommand
from app.execution.trade_executor import (
    OrderAck,
    OrderState,
    TradeExecutor,
    check_balance_sufficient,
    is_gas_ok,
    limit_price_with_slippage,
    round_to_tick,
    shares_from_usd,
)


# ----------------------------------------------------------------- pure helpers
def test_round_to_tick():
    assert math.isclose(round_to_tick(0.5234, 0.001, up=True), 0.524, rel_tol=1e-9)
    assert math.isclose(round_to_tick(0.5234, 0.001, up=False), 0.523, rel_tol=1e-9)


def test_limit_price_with_slippage():
    buy = limit_price_with_slippage(Side.BUY, 0.50, 0.02, 0.001)
    sell = limit_price_with_slippage(Side.SELL, 0.50, 0.02, 0.001)
    assert math.isclose(buy, 0.51, rel_tol=1e-9)   # pay up
    assert math.isclose(sell, 0.49, rel_tol=1e-9)  # accept down


def test_limit_price_clamped_below_one():
    buy = limit_price_with_slippage(Side.BUY, 0.99, 0.02, 0.001)
    assert buy <= 0.999


def test_shares_from_usd():
    assert shares_from_usd(100.0, 0.50) == 200.0
    assert shares_from_usd(100.0, 0.0) == 0.0


def test_is_gas_ok():
    assert is_gas_ok(100.0, 500.0) is True
    assert is_gas_ok(600.0, 500.0) is False


def test_check_balance_sufficient():
    assert check_balance_sufficient(1000, 10, 100, 0.5) == (True, None)
    ok, reason = check_balance_sufficient(1000, 0.1, 100, 0.5)
    assert ok is False and "gas" in reason
    ok2, reason2 = check_balance_sufficient(10, 10, 100, 0.5)
    assert ok2 is False and "USDC" in reason2


# --------------------------------------------------------- execute orchestration
class FakeExecutor(TradeExecutor):
    def __init__(self, gas=50.0, usdc=1000.0, native=10.0, ack=None, state=None):
        super().__init__()
        self._gas = gas
        self._usdc = usdc
        self._native = native
        self._ack = ack if ack is not None else OrderAck("o1", "live")
        self._state = state if state is not None else OrderState("matched", 0.51, 200.0)
        self.persisted = []
        self.last_order = None

    async def check_gas_price(self):
        return self._gas

    async def check_balances(self):
        return (self._usdc, self._native)

    async def _place_order(self, command, limit_price, shares):
        self.last_order = (limit_price, shares)
        return self._ack

    async def _poll_order(self, order_id):
        return self._state

    async def _persist_execution(self, *a, **k):
        self.persisted.append((a, k))


def _cmd(size=100.0, ref=0.50, side=Side.BUY):
    return TradeCommand(
        market_id="0xc",
        token_id="111",
        side=side,
        size_usd=size,
        reference_price=ref,
        limit_price=ref,
    )


@pytest.mark.asyncio
async def test_execute_happy_path():
    ex = FakeExecutor()
    res = await ex.execute(_cmd())
    assert res.success is True
    assert res.status == "matched"
    assert res.order_id == "o1"
    assert res.fill_price == 0.51
    # limit price applied slippage (0.50 -> 0.51), shares = 100 / 0.51
    assert math.isclose(ex.last_order[0], 0.51, rel_tol=1e-9)
    assert len(ex.persisted) == 1


@pytest.mark.asyncio
async def test_execute_gas_too_high():
    ex = FakeExecutor(gas=999.0)
    res = await ex.execute(_cmd())
    assert res.success is False
    assert "gas too high" in res.error


@pytest.mark.asyncio
async def test_execute_insufficient_usdc():
    ex = FakeExecutor(usdc=10.0)
    res = await ex.execute(_cmd(size=100.0))
    assert res.success is False
    assert "USDC" in res.error


@pytest.mark.asyncio
async def test_execute_no_reference_price():
    ex = FakeExecutor()
    cmd = TradeCommand(market_id="0xc", token_id="111", side=Side.BUY, size_usd=100.0)
    res = await ex.execute(cmd)
    assert res.success is False
    assert "reference price" in res.error


@pytest.mark.asyncio
async def test_execute_no_order_id_rejected():
    ex = FakeExecutor(ack=OrderAck(None, "rejected"))
    res = await ex.execute(_cmd())
    assert res.success is False
    assert res.status == "rejected"


@pytest.mark.asyncio
async def test_execute_kill_switch():
    ex = FakeExecutor()
    ex.settings = Settings(_env_file=None, kill_switch=True)
    res = await ex.execute(_cmd())
    assert res.success is False
    assert "kill switch" in res.error
