"""Inbound confirmation flow with stale-quote protection.

Handles a user's reply to a semi-automated alert. The decision is split into a
pure core (:func:`decide_confirmation`) and the I/O wrapper
(:class:`ConfirmationHandler`) so the branching is fully unit-tested.

On a ``BUY``/``SELL`` reply the live CLOB price is re-fetched and compared to the
price quoted when the alert was sent; if it has drifted beyond
``slippage_tolerance`` the confirmation is **rejected** (stale-quote protection).
Expired alerts and unrecognized replies are handled too.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.config import Settings, get_settings
from app.database import session_scope
from app.execution.price_client import PriceClient
from app.logger import get_logger
from app.models import Alert, AlertStatus, Side
from app.notifications.command_parser import (
    CommandAction,
    CommandParser,
    ParsedCommand,
    quote_drift,
    is_quote_stale,
)
from app.schemas import TradeCommand
from app.utils import utcnow

log = get_logger("confirmation")

_TERMINAL = {
    AlertStatus.CONFIRMED,
    AlertStatus.REJECTED,
    AlertStatus.EXPIRED,
    AlertStatus.ERROR,
}


class ConfirmationOutcome(BaseModel):
    accepted: bool
    status: AlertStatus | None = None
    action: CommandAction | None = None
    size_usd: float | None = None
    live_price: float | None = None
    drift: float | None = None
    reply: str


def decide_confirmation(
    parsed: ParsedCommand | None,
    quoted_price: float | None,
    alert_time: datetime,
    live_price: float | None,
    tolerance: float,
    now: datetime,
    expiry_sec: int,
) -> ConfirmationOutcome:
    """Pure decision for an inbound confirmation reply."""
    if parsed is None:
        return ConfirmationOutcome(
            accepted=False,
            reply="Unrecognized. Reply: BUY <amt>, SELL <amt>, or IGNORE.",
        )

    if parsed.action is CommandAction.IGNORE:
        return ConfirmationOutcome(
            accepted=False,
            status=AlertStatus.REJECTED,
            action=CommandAction.IGNORE,
            reply="Ignored. No action taken.",
        )

    # BUY / SELL from here on.
    if (now - alert_time).total_seconds() > expiry_sec:
        return ConfirmationOutcome(
            accepted=False,
            status=AlertStatus.EXPIRED,
            action=parsed.action,
            reply="Alert expired; not executed. Wait for a fresh signal.",
        )

    if live_price is None:
        return ConfirmationOutcome(
            accepted=False,
            status=AlertStatus.ERROR,
            action=parsed.action,
            reply="Could not fetch the live price; please try again shortly.",
        )

    if quoted_price is None:
        return ConfirmationOutcome(
            accepted=False,
            status=AlertStatus.ERROR,
            action=parsed.action,
            reply="No reference price on the alert; cannot verify slippage.",
        )

    drift = quote_drift(quoted_price, live_price)
    if is_quote_stale(quoted_price, live_price, tolerance):
        return ConfirmationOutcome(
            accepted=False,
            status=AlertStatus.REJECTED,
            action=parsed.action,
            live_price=live_price,
            drift=drift,
            reply=(
                f"Rejected: price moved {drift * 100:.1f}% "
                f"({quoted_price:.3f} -> {live_price:.3f}), beyond the "
                f"{tolerance * 100:.1f}% tolerance."
            ),
        )

    return ConfirmationOutcome(
        accepted=True,
        status=AlertStatus.CONFIRMED,
        action=parsed.action,
        size_usd=parsed.size_usd,
        live_price=live_price,
        drift=drift,
        reply=(
            f"Confirmed {parsed.action.value} ${parsed.size_usd:,.2f} "
            f"at ~{live_price:.3f}. Executing."
        ),
    )


class ConfirmationHandler:
    def __init__(
        self,
        settings: Settings | None = None,
        price_client: PriceClient | None = None,
        executor=None,
    ) -> None:
        self.settings = settings or get_settings()
        self.price_client = price_client or PriceClient()
        self.executor = executor

    async def handle_reply(
        self, message: str, alert_id: int | None = None, now: datetime | None = None
    ) -> ConfirmationOutcome:
        """Process an inbound reply against the pending (or given) alert."""
        now = now or utcnow()
        async with session_scope() as session:
            alert = await self._load_alert(session, alert_id)
            if alert is None:
                return ConfirmationOutcome(
                    accepted=False, reply="No pending alert to confirm."
                )

            parsed = CommandParser.parse(message)
            live_price: float | None = None
            if parsed is not None and parsed.action in (
                CommandAction.BUY,
                CommandAction.SELL,
            ):
                side = Side(parsed.action.value)
                live_price = await self.price_client.live_price(alert.token_id, side)

            outcome = decide_confirmation(
                parsed,
                alert.quoted_price,
                alert.time,
                live_price,
                self.settings.slippage_tolerance,
                now,
                self.settings.confirmation_expiry_sec,
            )

            alert.response = message
            if outcome.status is not None:
                alert.status = outcome.status
                if outcome.status in _TERMINAL:
                    alert.resolved_at = now

            command: TradeCommand | None = None
            if outcome.accepted and outcome.action and outcome.size_usd:
                command = TradeCommand(
                    market_id=alert.market_id or "",
                    token_id=alert.token_id or "",
                    side=Side(outcome.action.value),
                    size_usd=outcome.size_usd,
                    reference_price=alert.quoted_price,
                    limit_price=outcome.live_price,
                    alert_id=alert.id,
                )

        # Route to execution outside the alert's write transaction (Phase 6).
        if command is not None:
            if self.executor is not None:
                log.info("confirmed trade routed to executor (Phase 6)")
                await self.executor.execute(command)
            else:
                log.warning("trade confirmed but no executor wired (Phase 6)")
        return outcome

    async def _load_alert(self, session, alert_id: int | None) -> Alert | None:
        if alert_id is not None:
            return await session.get(Alert, alert_id)
        from sqlalchemy import select

        result = await session.execute(
            select(Alert)
            .where(Alert.status == AlertStatus.AWAITING_CONFIRMATION)
            .order_by(Alert.time.desc())
            .limit(1)
        )
        return result.scalars().first()
