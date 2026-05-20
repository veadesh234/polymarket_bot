from __future__ import annotations

import math

import pytest

from app.utils import clamp, kelly_fraction, price_move


def test_kelly_positive_edge():
    # f* = (p - c) / (1 - c) = (0.6 - 0.5) / 0.5 = 0.2
    assert math.isclose(kelly_fraction(0.6, 0.5), 0.2, rel_tol=1e-9)


def test_kelly_no_edge_returns_zero():
    assert kelly_fraction(0.5, 0.5) == 0.0
    assert kelly_fraction(0.4, 0.5) == 0.0


def test_kelly_full_confidence_caps_at_one():
    # p=1.0 => f* = (1 - c)/(1 - c) = 1.0
    assert kelly_fraction(1.0, 0.3) == 1.0


@pytest.mark.parametrize("c", [0.0, 1.0, -0.1, 1.2])
def test_kelly_rejects_invalid_price(c):
    with pytest.raises(ValueError):
        kelly_fraction(0.6, c)


def test_clamp():
    assert clamp(5, 0, 1) == 1
    assert clamp(-1, 0, 1) == 0
    assert clamp(0.5, 0, 1) == 0.5


def test_price_move_is_absolute_points():
    assert math.isclose(price_move(0.50, 0.545), 0.045, rel_tol=1e-9)
    assert math.isclose(price_move(0.545, 0.50), 0.045, rel_tol=1e-9)
