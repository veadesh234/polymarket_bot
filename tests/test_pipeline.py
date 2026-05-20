from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.models import Side, SignalType
from app.schemas import OpportunityResult, SignalResult
from app.pipeline import SignalPipeline


class FakeNotifier:
    def __init__(self):
        self.manual = []
        self.auto = []

    async def send_manual_alert(self, opp, size, market_label=None):
        self.manual.append((opp, size))
        return 1

    async def send_auto_executed(self, opp, size, price, market_label=None):
        self.auto.append((opp, size, price))
        return 2


def _auto_settings(**over):
    base = dict(
        _env_file=None,
        auto_execute_enabled=True,
        wallet_private_key="0xabc",
        auto_execute_threshold=0.7,
        alert_score_threshold=0.6,
    )
    base.update(over)
    return Settings(**base)


def _opp(score, side=Side.BUY, fair=0.7, price=0.5, token="111"):
    return OpportunityResult(
        market_id="0xc",
        token_id=token,
        side=side,
        score=score,
        fair_value=fair,
        market_price=price,
        edge=(fair - price) if (fair is not None and price is not None) else None,
        components={},
        signals=[],
    )


# ------------------------------------------------------- fair-value signal
def test_fair_value_signal():
    p = SignalPipeline(Settings(_env_file=None), notifier=FakeNotifier())
    sig = p.fair_value_signal(0.70, 0.50)  # edge 0.20, scale 0.10 -> score 1.0
    assert sig.signal_type == SignalType.FAIR_VALUE
    assert sig.side == Side.BUY
    assert sig.score == 1.0

    sig2 = p.fair_value_signal(0.45, 0.50)  # edge -0.05 -> score 0.5, SELL
    assert sig2.side == Side.SELL
    assert math.isclose(sig2.score, 0.5, rel_tol=1e-9)


# --------------------------------------------------------------- decide
def test_decide_ignore_below_alert():
    p = SignalPipeline(Settings(_env_file=None), notifier=FakeNotifier())
    assert p.decide(_opp(0.4)) == "ignore"


def test_decide_alert_when_auto_disabled():
    p = SignalPipeline(Settings(_env_file=None), notifier=FakeNotifier())
    assert p.decide(_opp(0.95)) == "alert"  # auto disabled by default


def test_decide_auto_and_alert_band():
    p = SignalPipeline(_auto_settings(), notifier=FakeNotifier())
    assert p.decide(_opp(0.9)) == "auto"          # >= 0.7 auto threshold
    assert p.decide(_opp(0.65)) == "alert"        # >= 0.6 alert, < 0.7 auto


def test_decide_kill_switch_overrides():
    p = SignalPipeline(_auto_settings(kill_switch=True), notifier=FakeNotifier())
    assert p.decide(_opp(0.99)) == "ignore"


# ----------------------------------------------------------- kelly sizing
def test_kelly_decision_side_aware():
    p = SignalPipeline(Settings(_env_file=None), notifier=FakeNotifier())
    buy = p.kelly_decision(_opp(0.8, side=Side.BUY, fair=0.7, price=0.5), is_auto=False)
    sell = p.kelly_decision(_opp(0.8, side=Side.SELL, fair=0.3, price=0.5), is_auto=False)
    assert buy.approved and buy.size_usd > 0
    # symmetric: SELL at fair 0.3/price 0.5 mirrors BUY at fair 0.7/price 0.5
    assert math.isclose(buy.size_usd, sell.size_usd, rel_tol=1e-9)


def test_kelly_decision_missing_fields():
    p = SignalPipeline(Settings(_env_file=None), notifier=FakeNotifier())
    d = p.kelly_decision(_opp(0.8, side=None, fair=0.7, price=0.5), is_auto=False)
    assert d.approved is False


# ---------------------------------------------------------------- handle
@pytest.mark.asyncio
async def test_handle_manual_alert_and_cooldown():
    fake = FakeNotifier()
    p = SignalPipeline(Settings(_env_file=None), notifier=fake)
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)

    action = await p.handle(_opp(0.8), now=now)
    assert action == "alert"
    assert len(fake.manual) == 1

    # Within cooldown for the same token -> suppressed.
    action2 = await p.handle(_opp(0.8), now=now + timedelta(seconds=10))
    assert action2 == "cooldown"
    assert len(fake.manual) == 1

    # After cooldown -> alerts again.
    action3 = await p.handle(_opp(0.8), now=now + timedelta(seconds=400))
    assert action3 == "alert"
    assert len(fake.manual) == 2


@pytest.mark.asyncio
async def test_handle_auto_execute():
    fake = FakeNotifier()
    p = SignalPipeline(_auto_settings(), notifier=fake)
    action = await p.handle(_opp(0.95))
    assert action == "auto"
    assert len(fake.auto) == 1
    assert len(fake.manual) == 0


@pytest.mark.asyncio
async def test_handle_ignore_below_threshold():
    fake = FakeNotifier()
    p = SignalPipeline(Settings(_env_file=None), notifier=fake)
    action = await p.handle(_opp(0.3))
    assert action == "ignore"
    assert not fake.manual and not fake.auto


@pytest.mark.asyncio
async def test_handle_auto_downgrades_to_manual_when_breaker_tripped():
    fake = FakeNotifier()
    p = SignalPipeline(_auto_settings(), notifier=fake)
    p.risk.trip_auto_breaker()  # force-disable auto-execution
    action = await p.handle(_opp(0.95))
    assert action == "alert"  # downgraded
    assert len(fake.manual) == 1
    assert len(fake.auto) == 0
