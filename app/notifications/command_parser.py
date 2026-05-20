"""Inbound WhatsApp command parsing.

Accepts the user's reply to a semi-automated alert. Supported grammar
(case-insensitive, extra whitespace tolerated)::

    BUY <amount_usd>
    SELL <amount_usd>
    IGNORE            (also: SKIP, NO, PASS)

This is pure logic with no I/O, so it is implemented and tested in Phase 1; the
stale-quote check that runs *after* a successful parse lives in Phase 5.
"""

from __future__ import annotations

import enum
import re

from pydantic import BaseModel


class CommandAction(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"
    IGNORE = "IGNORE"


class ParsedCommand(BaseModel):
    action: CommandAction
    size_usd: float | None = None


_IGNORE_WORDS = {"IGNORE", "SKIP", "NO", "PASS", "CANCEL"}
_TRADE_RE = re.compile(r"^(BUY|SELL)\s+\$?([0-9]+(?:\.[0-9]+)?)$", re.IGNORECASE)


class CommandParser:
    """Parse a raw inbound message into a :class:`ParsedCommand`."""

    @staticmethod
    def parse(message: str) -> ParsedCommand | None:
        """Return the parsed command, or ``None`` if the message is unrecognized."""
        if not message:
            return None
        text = message.strip()
        upper = text.upper()

        if upper in _IGNORE_WORDS:
            return ParsedCommand(action=CommandAction.IGNORE)

        m = _TRADE_RE.match(text)
        if m:
            action = CommandAction[m.group(1).upper()]
            size = float(m.group(2))
            if size <= 0:
                return None
            return ParsedCommand(action=action, size_usd=size)

        return None


def quote_drift(quoted_price: float, live_price: float) -> float:
    """Relative price drift between the quoted and live price.

    Returned as a fraction of the quoted price (``0.02`` == a 2% move). Used by
    the stale-quote guard to compare against ``slippage_tolerance``.
    """
    if quoted_price <= 0:
        return float("inf") if live_price != quoted_price else 0.0
    return abs(live_price - quoted_price) / quoted_price


def is_quote_stale(quoted_price: float, live_price: float, tolerance: float) -> bool:
    """Whether the live price has drifted beyond ``tolerance`` from the quote."""
    return quote_drift(quoted_price, live_price) > tolerance
