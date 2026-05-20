from __future__ import annotations

import pytest

from app.notifications.command_parser import CommandAction, CommandParser


@pytest.mark.parametrize(
    "text,action,size",
    [
        ("BUY 500", CommandAction.BUY, 500.0),
        ("buy 500", CommandAction.BUY, 500.0),
        ("SELL 250.5", CommandAction.SELL, 250.5),
        ("BUY $300", CommandAction.BUY, 300.0),
        ("  sell   42 ", CommandAction.SELL, 42.0),
    ],
)
def test_parse_trade_commands(text, action, size):
    cmd = CommandParser.parse(text)
    assert cmd is not None
    assert cmd.action == action
    assert cmd.size_usd == size


@pytest.mark.parametrize("text", ["IGNORE", "ignore", "skip", "No", "pass", "CANCEL"])
def test_parse_ignore(text):
    cmd = CommandParser.parse(text)
    assert cmd is not None
    assert cmd.action == CommandAction.IGNORE
    assert cmd.size_usd is None


@pytest.mark.parametrize("text", ["", "garbage", "BUY", "BUY -5", "BUY 0", "SELL abc"])
def test_parse_invalid(text):
    assert CommandParser.parse(text) is None
