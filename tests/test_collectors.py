from __future__ import annotations

import json
import math

from app.collectors.market_collector import is_in_scope, parse_market
from app.collectors.orderbook_stream import LocalBook, compute_snapshot
from app.collectors.trade_stream import TradeStream, parse_trade, trade_key
from app.collectors.wallet_tracker import (
    compute_wallet_stats,
    resolutions_from_markets,
)
from app.models import Side
from app.schemas import TradeEvent


# ------------------------------------------------------------ market parsing
def _raw_market(**over):
    raw = {
        "conditionId": "0xcond",
        "slug": "fed-hike-march",
        "question": "Will the Fed hike in March?",
        "clobTokenIds": json.dumps(["111", "222"]),
        "outcomes": json.dumps(["Yes", "No"]),
        "active": True,
        "closed": False,
        "negRisk": False,
        "tags": [{"slug": "fed"}, {"slug": "us-politics"}],
    }
    raw.update(over)
    return raw


def test_parse_market_basic():
    m = parse_market(_raw_market())
    assert m is not None
    assert m.condition_id == "0xcond"
    assert [t["token_id"] for t in m.tokens] == ["111", "222"]
    assert m.tokens[0]["outcome"] == "Yes"


def test_parse_market_resolved_prices():
    m = parse_market(
        _raw_market(closed=True, outcomePrices=json.dumps(["1", "0"]))
    )
    assert m is not None
    assert m.tokens[0]["resolved_price"] == 1.0
    assert m.tokens[1]["resolved_price"] == 0.0


def test_parse_market_rejects_missing_id_or_tokens():
    assert parse_market({"slug": "x"}) is None
    assert parse_market(_raw_market(clobTokenIds="[]")) is None


def test_is_in_scope():
    raw = _raw_market()
    assert is_in_scope(raw, [], []) is True  # no filter = accept all
    assert is_in_scope(raw, ["fed"], []) is True
    assert is_in_scope(raw, ["sports"], []) is False
    assert is_in_scope(raw, [], ["march"]) is True
    assert is_in_scope(raw, ["sports"], ["nonexistent"]) is False


# ------------------------------------------------------------- trade parsing
def test_parse_trade_basic():
    raw = {
        "proxyWallet": "0xWALLET",
        "side": "BUY",
        "asset": "111",
        "conditionId": "0xcond",
        "size": "200",
        "price": "0.45",
        "timestamp": 1_700_000_000,
        "transactionHash": "0xTX",
    }
    ev = parse_trade(raw)
    assert ev is not None
    assert ev.side == Side.BUY
    assert ev.token_id == "111"
    assert ev.taker_address == "0xWALLET"
    assert math.isclose(ev.notional, 0.45 * 200, rel_tol=1e-9)
    assert ev.time.tzinfo is not None
    assert ev.time.year == 2023


def test_parse_trade_millisecond_timestamp():
    ev = parse_trade(
        {"price": 0.5, "size": 10, "timestamp": 1_700_000_000_000, "asset": "1"}
    )
    assert ev is not None and ev.time.year == 2023


def test_parse_trade_rejects_incomplete():
    assert parse_trade({"asset": "1", "side": "BUY"}) is None


def test_trade_stream_dedup_and_filter():
    stream = TradeStream(token_filter={"111"})
    ev = parse_trade(
        {"price": 0.5, "size": 10, "asset": "111", "transactionHash": "0xA"}
    )
    other = parse_trade(
        {"price": 0.5, "size": 10, "asset": "999", "transactionHash": "0xB"}
    )
    assert stream._accept(ev) is True
    assert stream._accept(ev) is False  # duplicate rejected
    assert stream._accept(other) is False  # filtered out by token


def test_trade_key_stable():
    ev = parse_trade({"price": 0.5, "size": 10, "asset": "1", "id": "abc"})
    assert trade_key(ev) == "abc"


# --------------------------------------------------------------- order book
def test_local_book_snapshot_and_delta():
    book = LocalBook()
    book.apply_snapshot(
        {
            "bids": [{"price": "0.50", "size": "100"}],
            "asks": [{"price": "0.52", "size": "50"}],
        }
    )
    assert book.bid_levels() == [(0.50, 100.0)]
    # Delta: update bid size, remove the ask (size 0), add a new bid level.
    book.apply_price_change(
        {
            "changes": [
                {"price": "0.50", "size": "120", "side": "BUY"},
                {"price": "0.52", "size": "0", "side": "SELL"},
                {"price": "0.49", "size": "300", "side": "BUY"},
            ]
        }
    )
    assert book.bids == {0.50: 120.0, 0.49: 300.0}
    assert book.asks == {}


def test_compute_snapshot_math():
    bids = [(0.50, 100.0), (0.49, 200.0)]
    asks = [(0.52, 50.0), (0.53, 150.0)]
    snap = compute_snapshot(bids, asks, depth_levels=5, token_id="111")
    assert snap.best_bid == 0.50 and snap.best_ask == 0.52
    assert math.isclose(snap.mid_price, 0.51, rel_tol=1e-9)
    # micro = (100*0.52 + 50*0.50) / 150 = 0.513333...
    assert math.isclose(snap.micro_price, 77 / 150, rel_tol=1e-9)
    assert math.isclose(snap.spread, 0.02, rel_tol=1e-6)
    assert math.isclose(snap.bid_depth, 148.0, rel_tol=1e-9)
    assert math.isclose(snap.ask_depth, 105.5, rel_tol=1e-9)
    assert math.isclose(snap.imbalance, 42.5 / 253.5, rel_tol=1e-9)


def test_compute_snapshot_empty():
    snap = compute_snapshot([], [], depth_levels=5)
    assert snap.mid_price is None
    assert snap.imbalance == 0.0


# --------------------------------------------------------------- wallet stats
def _t(token, side, price, size):
    return TradeEvent(
        time="2024-01-01T00:00:00+00:00",
        token_id=token,
        side=side,
        price=price,
        size=size,
        notional=price * size,
    )


def test_compute_wallet_stats():
    trades = [
        _t("A", Side.BUY, 0.4, 100),   # resolves YES -> +60
        _t("B", Side.BUY, 0.7, 100),   # resolves NO  -> -70
        _t("C", Side.SELL, 0.8, 50),   # resolves NO  -> +40
    ]
    resolutions = {"A": 1.0, "B": 0.0, "C": 0.0}
    stats = compute_wallet_stats(
        "0xW", trades, resolutions, min_trades=2, score_threshold=0.6
    )
    assert math.isclose(stats.win_rate, 2 / 3, rel_tol=1e-9)
    assert math.isclose(stats.avg_edge, 0.7 / 3, rel_tol=1e-9)
    assert math.isclose(float(stats.realized_pnl), 30.0, rel_tol=1e-9)
    assert stats.sharpe is not None
    assert stats.is_smart is True


def test_compute_wallet_stats_no_settled():
    trades = [_t("X", Side.BUY, 0.5, 10)]
    stats = compute_wallet_stats("0xW", trades, {}, min_trades=1, score_threshold=0.5)
    assert stats.win_rate is None
    assert stats.smart_score == 0.0
    assert stats.is_smart is False


def test_resolutions_from_markets():
    class _M:
        def __init__(self, closed, tokens):
            self.closed = closed
            self.tokens = tokens

    markets = [
        _M(True, [{"token_id": "A", "resolved_price": 1.0}]),
        _M(False, [{"token_id": "B", "resolved_price": 0.0}]),  # not closed -> skip
        _M(True, [{"token_id": "C"}]),  # no resolved price -> skip
    ]
    assert resolutions_from_markets(markets) == {"A": 1.0}
