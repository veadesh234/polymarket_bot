"""Outbound WhatsApp alerts via Twilio.

Two alert shapes (see the spec's alerting flow):

* **Auto-executed** — ``⚡ AUTO-EXECUTED: [Market] | Side | Size | Price | Score``.
* **Semi-automated** — market, current price, fair value, edge, whale size,
  wallet win rate, score, and the suggested Kelly size; prompts a
  ``BUY <amt>`` / ``SELL <amt>`` / ``IGNORE`` reply.

The message *formatters* are pure and unit-tested. The Twilio client is imported
lazily and, when credentials are absent, the notifier runs in **dry-run** mode
(logs the message instead of sending) so the rest of the system is exercisable
without Twilio configured. Every alert is persisted to the ``alerts`` table and
its id returned so inbound replies (Phase 5) can be correlated.
"""

from __future__ import annotations

import asyncio

from app.config import Settings, get_settings
from app.database import session_scope
from app.logger import get_logger
from app.models import Alert, AlertStatus, SignalType
from app.schemas import OpportunityResult

log = get_logger("whatsapp")


def format_auto_executed(
    market: str, side: str, size_usd: float, price: float, score: float
) -> str:
    return (
        f"⚡ AUTO-EXECUTED: {market} | {side} | "
        f"${size_usd:,.2f} | {price:.3f} | score={score:.2f}"
    )


def format_manual_alert(
    market: str,
    price: float | None,
    fair_value: float | None,
    edge: float | None,
    whale_size: float | None,
    win_rate: float | None,
    score: float,
    side: str | None,
    suggested_size_usd: float,
) -> str:
    def fmt(v, spec=".3f"):
        return format(v, spec) if v is not None else "n/a"

    return (
        f"🔔 SIGNAL: {market}\n"
        f"Side: {side or 'n/a'}\n"
        f"Price: {fmt(price)} | Fair: {fmt(fair_value)} | "
        f"Edge: {fmt(edge)}\n"
        f"Whale size: {fmt(whale_size, ',.0f') if whale_size is not None else 'n/a'}"
        f" | Wallet win rate: "
        f"{fmt(win_rate * 100, '.1f') + '%' if win_rate is not None else 'n/a'}\n"
        f"Score: {score:.2f}\n"
        f"Suggested Kelly bet: ${suggested_size_usd:,.2f}\n"
        f"Reply: BUY <amt> | SELL <amt> | IGNORE"
    )


def _extract_context(
    opportunity: OpportunityResult,
) -> tuple[float | None, float | None]:
    """Pull whale notional and wallet win rate out of the component signals."""
    whale_size = None
    win_rate = None
    for sig in opportunity.signals:
        if sig.signal_type == SignalType.WHALE and sig.details:
            whale_size = sig.details.get("notional")
        if sig.signal_type == SignalType.SMART_WALLET and sig.details:
            win_rate = sig.details.get("win_rate")
    return whale_size, win_rate


class WhatsAppNotifier:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = self._build_client()

    def _build_client(self):
        sid = self.settings.twilio_account_sid
        token = self.settings.twilio_auth_token.get_secret_value()
        if not sid or not token:
            log.warning("Twilio credentials missing; WhatsApp notifier in dry-run mode")
            return None
        from twilio.rest import Client  # lazy import

        return Client(sid, token)

    @property
    def dry_run(self) -> bool:
        return self._client is None

    async def _send(self, body: str) -> str | None:
        """Send the message body via Twilio (or log it in dry-run). Returns SID."""
        if self._client is None:
            log.info("[dry-run whatsapp]\n{}", body)
            return None
        # Twilio's client is synchronous; offload to a thread.
        msg = await asyncio.to_thread(
            self._client.messages.create,
            from_=self.settings.twilio_whatsapp_from,
            to=self.settings.twilio_whatsapp_to,
            body=body,
        )
        return msg.sid

    async def send_auto_executed(
        self,
        opportunity: OpportunityResult,
        size_usd: float,
        price: float,
        market_label: str | None = None,
    ) -> int:
        market = market_label or opportunity.market_id or "?"
        side = opportunity.side.value if opportunity.side else "?"
        body = format_auto_executed(market, side, size_usd, price, opportunity.score)
        sid = await self._send(body)
        return await self._persist(
            opportunity,
            AlertStatus.AUTO_EXECUTED,
            quoted_price=price,
            suggested_size_usd=size_usd,
            sid=sid,
            body=body,
        )

    async def send_manual_alert(
        self,
        opportunity: OpportunityResult,
        suggested_size_usd: float,
        market_label: str | None = None,
    ) -> int:
        whale_size, win_rate = _extract_context(opportunity)
        market = market_label or opportunity.market_id or "?"
        body = format_manual_alert(
            market=market,
            price=opportunity.market_price,
            fair_value=opportunity.fair_value,
            edge=opportunity.edge,
            whale_size=whale_size,
            win_rate=win_rate,
            score=opportunity.score,
            side=opportunity.side.value if opportunity.side else None,
            suggested_size_usd=suggested_size_usd,
        )
        sid = await self._send(body)
        return await self._persist(
            opportunity,
            AlertStatus.AWAITING_CONFIRMATION,
            quoted_price=opportunity.market_price,
            suggested_size_usd=suggested_size_usd,
            sid=sid,
            body=body,
        )

    async def _persist(
        self,
        opportunity: OpportunityResult,
        status: AlertStatus,
        quoted_price: float | None,
        suggested_size_usd: float | None,
        sid: str | None,
        body: str,
    ) -> int:
        alert = Alert(
            market_id=opportunity.market_id,
            token_id=opportunity.token_id,
            status=status,
            quoted_price=quoted_price,
            suggested_size_usd=suggested_size_usd,
            score=opportunity.score,
            message_sid=sid,
            payload={"body": body, "components": opportunity.components},
        )
        async with session_scope() as session:
            session.add(alert)
            await session.flush()
            return alert.id
