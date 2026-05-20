"""Order book snapshot collector.

Consumes the Polymarket CLOB ``market`` websocket channel, maintaining a live L2
book per tracked token from ``book`` (full) and ``price_change`` (delta) events.
On a fixed interval it computes derived snapshots — mid-price, volume-weighted
micro-price, spread, top-N depth, and depth imbalance — and persists them to the
``orderbook_snapshots`` hypertable for the imbalance / fair-value signals.

:class:`LocalBook` and :func:`compute_snapshot` are pure and unit-tested; the
websocket transport handles subscription and reconnect-with-backoff.
"""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timezone
from typing import Any

import aiohttp
from sqlalchemy import insert

from app.collectors import BaseCollector
from app.config import get_settings
from app.database import session_scope
from app.models import OrderbookSnapshot
from app.schemas import OrderbookLevel, OrderbookSnapshotData


def _f(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class LocalBook:
    """In-memory L2 book for one token, updated by snapshot/delta messages."""

    def __init__(self) -> None:
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}

    @staticmethod
    def _levels(raw: Any) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for lvl in raw or []:
            if isinstance(lvl, dict):
                price, size = _f(lvl.get("price")), _f(lvl.get("size"))
            elif isinstance(lvl, (list, tuple)) and len(lvl) >= 2:
                price, size = _f(lvl[0]), _f(lvl[1])
            else:
                continue
            if price is not None and size is not None:
                out.append((price, size))
        return out

    def apply_snapshot(self, message: dict) -> None:
        """Replace the book from a full ``book`` event."""
        self.bids = {}
        self.asks = {}
        for price, size in self._levels(message.get("bids") or message.get("buys")):
            if size > 0:
                self.bids[price] = size
        for price, size in self._levels(message.get("asks") or message.get("sells")):
            if size > 0:
                self.asks[price] = size

    def _apply_side(self, side: str, price: float, size: float) -> None:
        book = self.bids if side == "BUY" else self.asks
        if size <= 0:
            book.pop(price, None)
        else:
            book[price] = size

    def apply_price_change(self, message: dict) -> None:
        """Apply a ``price_change`` delta event."""
        changes = message.get("changes")
        if changes:
            for ch in changes:
                price, size = _f(ch.get("price")), _f(ch.get("size"))
                side = str(ch.get("side", "")).upper()
                if price is not None and size is not None and side in ("BUY", "SELL"):
                    self._apply_side(side, price, size)
            return
        for price, size in self._levels(message.get("buys")):
            self._apply_side("BUY", price, size)
        for price, size in self._levels(message.get("sells")):
            self._apply_side("SELL", price, size)

    def bid_levels(self) -> list[tuple[float, float]]:
        return sorted(self.bids.items(), key=lambda x: x[0], reverse=True)

    def ask_levels(self) -> list[tuple[float, float]]:
        return sorted(self.asks.items(), key=lambda x: x[0])


def compute_snapshot(
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
    depth_levels: int,
    token_id: str | None = None,
    market_id: str | None = None,
    time: datetime | None = None,
) -> OrderbookSnapshotData:
    """Compute derived order-book metrics from sorted bid/ask levels.

    ``bids`` must be sorted by price descending and ``asks`` ascending.

    * ``micro_price`` is the size-weighted mid: ``(Qb*Pa + Qa*Pb) / (Qb + Qa)``
      using top-of-book sizes — it leans toward the side with *less* size, i.e.
      the direction price is more likely to move.
    * ``imbalance`` is ``(bid_depth - ask_depth) / (bid_depth + ask_depth)`` over
      the top ``depth_levels``, in ``[-1, 1]`` (positive = bid-heavy).
    """
    time = time or datetime.now(timezone.utc)
    best_bid = bids[0][0] if bids else None
    best_ask = asks[0][0] if asks else None

    mid = None
    if best_bid is not None and best_ask is not None:
        mid = (best_bid + best_ask) / 2.0

    micro = mid
    if bids and asks:
        qb, qa = bids[0][1], asks[0][1]
        if qb + qa > 0:
            micro = (qb * best_ask + qa * best_bid) / (qb + qa)

    spread = None
    if best_bid is not None and best_ask is not None:
        spread = best_ask - best_bid

    bid_depth = sum(p * s for p, s in bids[:depth_levels])
    ask_depth = sum(p * s for p, s in asks[:depth_levels])
    total_depth = bid_depth + ask_depth
    imbalance = (bid_depth - ask_depth) / total_depth if total_depth > 0 else 0.0

    return OrderbookSnapshotData(
        time=time,
        market_id=market_id,
        token_id=token_id,
        bids=[OrderbookLevel(price=p, size=s) for p, s in bids[:depth_levels]],
        asks=[OrderbookLevel(price=p, size=s) for p, s in asks[:depth_levels]],
        best_bid=best_bid,
        best_ask=best_ask,
        mid_price=mid,
        micro_price=micro,
        spread=spread,
        bid_depth=bid_depth,
        ask_depth=ask_depth,
        imbalance=imbalance,
    )


class OrderbookStream(BaseCollector):
    name = "orderbook"

    def __init__(self, token_ids: list[str] | None = None) -> None:
        super().__init__()
        self.settings = get_settings()
        self._token_ids = list(token_ids or [])
        self._books: dict[str, LocalBook] = {}
        self._market_of: dict[str, str | None] = {}

    def set_tokens(self, token_ids: list[str]) -> None:
        self._token_ids = list(token_ids)

    def _book(self, token_id: str) -> LocalBook:
        return self._books.setdefault(token_id, LocalBook())

    def handle_message(self, message: dict) -> None:
        """Route one parsed websocket message into the local books."""
        event_type = message.get("event_type") or message.get("type")
        token_id = message.get("asset_id") or message.get("asset")
        if not token_id:
            return
        if message.get("market"):
            self._market_of[token_id] = message.get("market")
        if event_type == "book":
            self._book(token_id).apply_snapshot(message)
        elif event_type == "price_change":
            self._book(token_id).apply_price_change(message)

    def snapshot(self, token_id: str) -> OrderbookSnapshotData | None:
        """Compute the current derived snapshot for ``token_id``."""
        book = self._books.get(token_id)
        if book is None:
            return None
        return compute_snapshot(
            book.bid_levels(),
            book.ask_levels(),
            self.settings.orderbook_depth_levels,
            token_id=token_id,
            market_id=self._market_of.get(token_id),
        )

    async def _persist_all(self) -> None:
        rows = []
        for token_id in list(self._books):
            snap = self.snapshot(token_id)
            if snap is None or snap.mid_price is None:
                continue
            rows.append(
                {
                    "time": snap.time,
                    "market_id": snap.market_id,
                    "token_id": snap.token_id,
                    "best_bid": snap.best_bid,
                    "best_ask": snap.best_ask,
                    "mid_price": snap.mid_price,
                    "micro_price": snap.micro_price,
                    "spread": snap.spread,
                    "bid_depth": snap.bid_depth,
                    "ask_depth": snap.ask_depth,
                    "imbalance": snap.imbalance,
                    "bids": [[lvl.price, lvl.size] for lvl in snap.bids],
                    "asks": [[lvl.price, lvl.size] for lvl in snap.asks],
                }
            )
        if rows:
            async with session_scope() as session:
                await session.execute(insert(OrderbookSnapshot), rows)

    async def _snapshot_loop(self) -> None:
        interval = self.settings.orderbook_snapshot_interval_sec
        while not self._stop.is_set():
            try:
                await self._persist_all()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("snapshot persist failed: {}", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _consume(self) -> None:
        if not self._token_ids:
            self.log.warning("no tokens to subscribe; orderbook stream idle")
            await self._stop.wait()
            return
        sub = {"assets_ids": self._token_ids, "type": "market"}
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(self.settings.clob_ws_url) as ws:
                await ws.send_json(sub)
                self.log.info("subscribed to {} tokens", len(self._token_ids))
                async for msg in ws:
                    if self._stop.is_set():
                        break
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    payload = json.loads(msg.data)
                    messages = payload if isinstance(payload, list) else [payload]
                    for m in messages:
                        if isinstance(m, dict):
                            self.handle_message(m)

    async def run(self) -> None:
        snap_task = asyncio.create_task(self._snapshot_loop(), name="ob-snapshot")
        backoff = 1.0
        try:
            while not self._stop.is_set():
                try:
                    await self._consume()
                    backoff = 1.0
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("websocket error: {}; reconnecting", exc)
                    jitter = random.uniform(0, backoff)
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=jitter)
                    except asyncio.TimeoutError:
                        pass
                    backoff = min(
                        backoff * 2, self.settings.ws_max_reconnect_backoff_sec
                    )
        finally:
            snap_task.cancel()
