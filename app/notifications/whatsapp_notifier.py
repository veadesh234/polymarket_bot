"""Outbound WhatsApp alerts via Twilio (Phase 4).

Two alert shapes:
* Auto-executed: ``⚡ AUTO-EXECUTED: [Market] | Side | Size | Price | Score``.
* Semi-automated: market, current price, fair value, edge, whale size, wallet
  win rate, score, and the suggested Kelly bet size — prompting a BUY/SELL/IGNORE
  reply.

Inbound replies arrive via a Twilio webhook (handled by the FastAPI app) and are
parsed by :mod:`app.notifications.command_parser`.
"""

from __future__ import annotations

from app.config import get_settings
from app.logger import get_logger
from app.schemas import OpportunityResult

log = get_logger("whatsapp")


class WhatsAppNotifier:
    def __init__(self) -> None:
        self.settings = get_settings()

    async def send_auto_executed(
        self, opportunity: OpportunityResult, size_usd: float, price: float
    ) -> str:
        """Send the auto-execution confirmation alert. Returns the message SID."""
        raise NotImplementedError("WhatsAppNotifier is implemented in Phase 4")

    async def send_manual_alert(
        self, opportunity: OpportunityResult, suggested_size_usd: float
    ) -> str:
        """Send the semi-automated alert requesting BUY/SELL/IGNORE."""
        raise NotImplementedError("WhatsAppNotifier is implemented in Phase 4")
