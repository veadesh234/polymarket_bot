from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from app.confirmation import decide_confirmation
from app.execution.price_client import parse_midpoint, parse_price
from app.models import AlertStatus
from app.notifications.command_parser import (
    CommandAction,
    ParsedCommand,
    is_quote_stale,
    quote_drift,
)

NOW = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------- stale quote
def test_quote_drift():
    assert math.isclose(quote_drift(0.50, 0.51), 0.02, rel_tol=1e-9)
    assert quote_drift(0.0, 0.0) == 0.0
    assert quote_drift(0.0, 0.1) == float("inf")


def test_is_quote_stale():
    assert is_quote_stale(0.50, 0.52, 0.02) is True   # drift 0.04 > 0.02
    assert is_quote_stale(0.50, 0.505, 0.02) is False  # drift 0.01
    assert is_quote_stale(0.50, 0.508, 0.02) is False  # drift 0.016 < 0.02


# ------------------------------------------------------------- price parsing
def test_parse_midpoint_and_price():
    assert parse_midpoint({"mid": "0.52"}) == 0.52
    assert parse_midpoint({"midpoint": "0.4"}) == 0.4
    assert parse_midpoint({}) is None
    assert parse_price({"price": "0.33"}) == 0.33
    assert parse_price({"price": None}) is None


# ----------------------------------------------------- decide_confirmation
def _buy(size=500.0):
    return ParsedCommand(action=CommandAction.BUY, size_usd=size)


def test_decide_unrecognized():
    out = decide_confirmation(None, 0.5, NOW, 0.5, 0.02, NOW, 900)
    assert out.accepted is False
    assert out.status is None
    assert "Unrecognized" in out.reply


def test_decide_ignore():
    out = decide_confirmation(
        ParsedCommand(action=CommandAction.IGNORE), 0.5, NOW, None, 0.02, NOW, 900
    )
    assert out.accepted is False
    assert out.status == AlertStatus.REJECTED


def test_decide_confirmed_within_tolerance():
    out = decide_confirmation(_buy(500), 0.50, NOW, 0.505, 0.02, NOW, 900)
    assert out.accepted is True
    assert out.status == AlertStatus.CONFIRMED
    assert out.size_usd == 500.0
    assert "Confirmed BUY" in out.reply


def test_decide_rejected_stale():
    out = decide_confirmation(_buy(500), 0.50, NOW, 0.60, 0.02, NOW, 900)
    assert out.accepted is False
    assert out.status == AlertStatus.REJECTED
    assert math.isclose(out.drift, 0.2, rel_tol=1e-9)
    assert "Rejected" in out.reply


def test_decide_expired():
    old = NOW - timedelta(seconds=1000)
    out = decide_confirmation(_buy(500), 0.50, old, 0.50, 0.02, NOW, 900)
    assert out.accepted is False
    assert out.status == AlertStatus.EXPIRED


def test_decide_missing_live_price():
    out = decide_confirmation(_buy(500), 0.50, NOW, None, 0.02, NOW, 900)
    assert out.accepted is False
    assert out.status == AlertStatus.ERROR


def test_decide_missing_quoted_price():
    out = decide_confirmation(_buy(500), None, NOW, 0.5, 0.02, NOW, 900)
    assert out.accepted is False
    assert out.status == AlertStatus.ERROR
