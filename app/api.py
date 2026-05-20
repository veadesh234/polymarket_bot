"""FastAPI app: health check + Twilio inbound WhatsApp webhook.

Run with ``uvicorn app.api:app`` (the compose ``dashboard`` service does this).
Twilio POSTs the user's reply (``application/x-www-form-urlencoded``) here; we
feed it to the :class:`~app.confirmation.ConfirmationHandler` and respond with
TwiML so Twilio relays the result back to the user.

The form body is parsed manually (``urllib.parse``) to avoid a hard dependency on
``python-multipart``.
"""

from __future__ import annotations

import urllib.parse
from xml.sax.saxutils import escape

from fastapi import FastAPI, Request, Response

from app import __version__
from app.config import get_settings
from app.confirmation import ConfirmationHandler
from app.execution.trade_executor import TradeExecutor
from app.logger import get_logger, setup_logging
from app.models import ExecutionMode

setup_logging()
log = get_logger("api")

app = FastAPI(title="Polymarket Bot", version=__version__)
_handler = ConfirmationHandler(executor=TradeExecutor(mode=ExecutionMode.MANUAL))


def _twiml(message: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Message>{escape(message)}</Message></Response>"
    )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/status")
async def status() -> dict[str, object]:
    """Operational snapshot of the safety-relevant flags (no secrets)."""
    s = get_settings()
    return {
        "version": __version__,
        "env": s.app_env,
        "auto_execute_enabled": s.auto_execute_enabled,
        "auto_execute_threshold": s.auto_execute_threshold,
        "kill_switch": s.kill_switch,
        "alert_score_threshold": s.alert_score_threshold,
    }


@app.post("/webhooks/twilio")
async def twilio_webhook(request: Request) -> Response:
    raw = (await request.body()).decode("utf-8", errors="replace")
    form = urllib.parse.parse_qs(raw)
    body = (form.get("Body", [""])[0]).strip()
    sender = form.get("From", [""])[0]
    log.info("inbound whatsapp from {}: {!r}", sender, body)

    outcome = await _handler.handle_reply(body)
    return Response(content=_twiml(outcome.reply), media_type="application/xml")
