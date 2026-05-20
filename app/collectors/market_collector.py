"""Market universe collector.

Polls the Polymarket Gamma REST API for active markets, filters them to the
in-scope categories (via configured tag slugs and/or question keywords), upserts
them into the ``markets`` table, and exposes the set of CLOB token IDs the
streaming collectors should subscribe to.

The parsing (:func:`parse_market`) and scope filtering (:func:`is_in_scope`) are
pure functions so they can be unit-tested without hitting the network.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import aiohttp
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collectors import BaseCollector, fetch_json
from app.config import get_settings
from app.database import session_scope
from app.models import Market
from app.schemas import MarketData


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _coerce_list(value: Any) -> list:
    """Gamma encodes some array fields as JSON strings; normalize to a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except (json.JSONDecodeError, ValueError):
            return []
    return []


def parse_market(raw: dict) -> MarketData | None:
    """Normalize a raw Gamma market object into :class:`MarketData`.

    Returns ``None`` when the record lacks a condition id or has no tradable
    tokens (we cannot subscribe to it).
    """
    condition_id = raw.get("conditionId") or raw.get("condition_id")
    if not condition_id:
        return None

    token_ids = _coerce_list(raw.get("clobTokenIds") or raw.get("clob_token_ids"))
    outcomes = _coerce_list(raw.get("outcomes"))
    # Resolved markets carry final outcome prices ("1"/"0") per outcome index.
    outcome_prices = _coerce_list(raw.get("outcomePrices") or raw.get("outcome_prices"))
    tokens: list[dict] = []
    for i, tid in enumerate(token_ids):
        token: dict[str, Any] = {
            "token_id": str(tid),
            "outcome": outcomes[i] if i < len(outcomes) else None,
        }
        if i < len(outcome_prices):
            rp = _to_float(outcome_prices[i])
            if rp is not None:
                token["resolved_price"] = rp
        tokens.append(token)

    if not tokens:
        return None

    category = raw.get("category")
    if not category:
        tags = _coerce_list(raw.get("tags"))
        if tags:
            first = tags[0]
            category = first.get("slug") if isinstance(first, dict) else str(first)

    return MarketData(
        condition_id=str(condition_id),
        slug=raw.get("slug"),
        question=raw.get("question"),
        category=category,
        tokens=tokens,
        active=bool(raw.get("active", True)),
        closed=bool(raw.get("closed", False)),
        neg_risk=bool(raw.get("negRisk") or raw.get("neg_risk") or False),
        min_tick_size=_to_float(raw.get("orderPriceMinTickSize")),
        end_date=_parse_dt(raw.get("endDate") or raw.get("end_date")),
    )


def _to_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _tag_slugs(raw: dict) -> set[str]:
    slugs: set[str] = set()
    for tag in _coerce_list(raw.get("tags")):
        if isinstance(tag, dict):
            slug = tag.get("slug") or tag.get("label")
            if slug:
                slugs.add(str(slug).lower())
        elif tag:
            slugs.add(str(tag).lower())
    if raw.get("category"):
        slugs.add(str(raw["category"]).lower())
    return slugs


def is_in_scope(
    raw: dict, tags: list[str], keywords: list[str]
) -> bool:
    """Whether a raw market matches the configured tag/keyword scope.

    Empty ``tags`` and ``keywords`` means "accept everything". Otherwise a market
    matches if any of its tag slugs is in ``tags`` OR its question contains any
    of ``keywords`` (both compared case-insensitively).
    """
    if not tags and not keywords:
        return True
    if tags and _tag_slugs(raw) & set(tags):
        return True
    if keywords:
        question = str(raw.get("question") or "").lower()
        if any(kw in question for kw in keywords):
            return True
    return False


class MarketCollector(BaseCollector):
    name = "market"

    def __init__(self) -> None:
        super().__init__()
        self.settings = get_settings()
        self._token_ids: set[str] = set()

    async def fetch_markets(self) -> list[MarketData]:
        """Fetch and parse all in-scope active markets from the Gamma API."""
        s = self.settings
        url = f"{s.gamma_api_url}/markets"
        out: list[MarketData] = []
        async with aiohttp.ClientSession() as session:
            for page in range(s.gamma_max_pages):
                params = {
                    "active": "true",
                    "closed": "false",
                    "limit": s.gamma_page_limit,
                    "offset": page * s.gamma_page_limit,
                }
                batch = await fetch_json(session, url, params=params)
                if not batch:
                    break
                for raw in batch:
                    if not is_in_scope(
                        raw, s.tracked_tags_list, s.tracked_keywords_list
                    ):
                        continue
                    parsed = parse_market(raw)
                    if parsed is not None:
                        out.append(parsed)
                if len(batch) < s.gamma_page_limit:
                    break
        self.log.info("Fetched {} in-scope markets", len(out))
        return out

    async def upsert_markets(self, markets: list[MarketData]) -> None:
        """Upsert markets into the DB and refresh the tracked token set."""
        if not markets:
            return
        rows = [
            {
                "condition_id": m.condition_id,
                "slug": m.slug,
                "question": m.question,
                "category": m.category,
                "tokens": m.tokens,
                "active": m.active,
                "closed": m.closed,
                "neg_risk": m.neg_risk,
                "min_tick_size": m.min_tick_size,
                "end_date": m.end_date,
            }
            for m in markets
        ]
        stmt = pg_insert(Market).values(rows)
        update_cols = {
            c: stmt.excluded[c]
            for c in (
                "slug",
                "question",
                "category",
                "tokens",
                "active",
                "closed",
                "neg_risk",
                "min_tick_size",
                "end_date",
            )
        }
        stmt = stmt.on_conflict_do_update(
            index_elements=[Market.condition_id], set_=update_cols
        )
        async with session_scope() as session:
            await session.execute(stmt)

        token_ids: set[str] = set()
        for m in markets:
            for t in m.tokens:
                if t.get("token_id"):
                    token_ids.add(str(t["token_id"]))
        self._token_ids = token_ids

    def tracked_token_ids(self) -> list[str]:
        """Token IDs from the most recent in-scope fetch."""
        return sorted(self._token_ids)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                markets = await self.fetch_markets()
                await self.upsert_markets(markets)
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                self.log.exception("market poll failed: {}", exc)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.market_poll_interval_sec
                )
            except asyncio.TimeoutError:
                pass
