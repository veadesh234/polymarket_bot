"""Trade ingestion collector.

Continuously polls the Polymarket data API ``/trades`` feed (which, unlike the
CLOB websocket price feed, carries the trader's wallet address — essential for
whale and smart-wallet detection), normalizes each fill into a
:class:`~app.schemas.TradeEvent`, deduplicates, persists to the ``trades``
hypertable, and fans events out to registered async callbacks (the signal
pipeline subscribes here in Phase 3).

:func:`parse_trade` and :func:`trade_key` are pure and unit-tested.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import aiohttp
from sqlalchemy import insert

from app.collectors import BaseCollector, fetch_json
from app.config import get_settings
from app.database import session_scope
from app.models import Side, Trade
from app.schemas import TradeEvent

TradeCallback = Callable[[TradeEvent], Awaitable[None]]


def _to_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_side(value: Any) -> Side | None:
    if value is None:
        return None
    v = str(value).upper()
    if v in ("BUY", "B", "BID"):
        return Side.BUY
    if v in ("SELL", "S", "ASK"):
        return Side.SELL
    return None


def _parse_ts(value: Any) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    # Heuristic: treat large values as milliseconds.
    if ts > 1e12:
        ts /= 1000.0
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def trade_key(event: TradeEvent) -> str:
    """Stable dedup key for a trade event."""
    if event.trade_id:
        return event.trade_id
    return f"{event.tx_hash}:{event.token_id}:{event.side}:{event.size}:{event.price}"


def parse_trade(raw: dict) -> TradeEvent | None:
    """Normalize a raw data-api trade record into :class:`TradeEvent`."""
    price = _to_float(raw.get("price"))
    size = _to_float(raw.get("size"))
    if price is None or size is None:
        return None

    token_id = raw.get("asset") or raw.get("asset_id") or raw.get("token_id")
    market_id = raw.get("conditionId") or raw.get("market") or raw.get("condition_id")
    wallet = (
        raw.get("proxyWallet")
        or raw.get("proxy_wallet")
        or raw.get("taker")
        or raw.get("taker_address")
    )
    tx_hash = raw.get("transactionHash") or raw.get("transaction_hash")

    tx_part = tx_hash or "notx"
    explicit_id = raw.get("id") or raw.get("tradeId")
    trade_id = str(explicit_id) if explicit_id else f"{tx_part}:{token_id}:{price}:{size}"

    return TradeEvent(
        time=_parse_ts(raw.get("timestamp") or raw.get("time")),
        trade_id=trade_id,
        market_id=str(market_id) if market_id else None,
        token_id=str(token_id) if token_id else None,
        side=_parse_side(raw.get("side")),
        price=price,
        size=size,
        notional=round(price * size, 6),
        maker_address=(raw.get("maker") or raw.get("maker_address")),
        taker_address=str(wallet) if wallet else None,
        tx_hash=str(tx_hash) if tx_hash else None,
    )


class TradeStream(BaseCollector):
    name = "trades"

    def __init__(
        self,
        token_filter: set[str] | None = None,
        callbacks: list[TradeCallback] | None = None,
    ) -> None:
        super().__init__()
        self.settings = get_settings()
        # When set, only ingest trades for these token IDs.
        self.token_filter = token_filter
        self._callbacks: list[TradeCallback] = callbacks or []
        # Bounded LRU of seen dedup keys to avoid re-ingesting the same fill.
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._seen_max = 50_000

    def add_callback(self, cb: TradeCallback) -> None:
        self._callbacks.append(cb)

    def _is_new(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen[key] = None
        if len(self._seen) > self._seen_max:
            self._seen.popitem(last=False)
        return True

    def _accept(self, event: TradeEvent) -> bool:
        if self.token_filter is not None:
            if event.token_id not in self.token_filter:
                return False
        return self._is_new(trade_key(event))

    async def fetch_recent(self) -> list[TradeEvent]:
        """Fetch and parse the most recent trades, filtered and deduplicated."""
        s = self.settings
        url = f"{s.data_api_url}/trades"
        params = {"limit": s.trade_poll_limit, "takerOnly": "false"}
        async with aiohttp.ClientSession() as session:
            batch = await fetch_json(session, url, params=params)
        events: list[TradeEvent] = []
        for raw in batch or []:
            parsed = parse_trade(raw)
            if parsed is not None and self._accept(parsed):
                events.append(parsed)
        return events

    async def persist(self, events: list[TradeEvent]) -> None:
        if not events:
            return
        rows = [
            {
                "time": e.time,
                "trade_id": e.trade_id,
                "market_id": e.market_id,
                "token_id": e.token_id,
                "side": e.side,
                "price": e.price,
                "size": e.size,
                "notional": e.notional,
                "maker_address": e.maker_address,
                "taker_address": e.taker_address,
                "tx_hash": e.tx_hash,
            }
            for e in events
        ]
        async with session_scope() as session:
            await session.execute(insert(Trade), rows)

    async def _dispatch(self, events: list[TradeEvent]) -> None:
        for event in events:
            for cb in self._callbacks:
                try:
                    await cb(event)
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("trade callback failed: {}", exc)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                events = await self.fetch_recent()
                await self.persist(events)
                await self._dispatch(events)
                if events:
                    self.log.debug("ingested {} new trades", len(events))
            except Exception as exc:  # noqa: BLE001
                self.log.exception("trade poll failed: {}", exc)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.trade_poll_interval_sec
                )
            except asyncio.TimeoutError:
                pass
