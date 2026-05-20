"""Application entrypoint and async supervisor.

Usage::

    python -m app.main init-db    # create extension, tables, and hypertables
    python -m app.main config     # print the (secret-redacted) effective config
    python -m app.main run        # start the supervised collector/signal loop

The ``run`` supervisor is wired up incrementally across phases; in Phase 1 it
starts the logging/DB scaffolding and blocks on a stop event so the process
lifecycle (signals, graceful shutdown) is exercisable end-to-end.
"""

from __future__ import annotations

import argparse
import asyncio
import signal

from app.collectors.market_collector import MarketCollector
from app.collectors.orderbook_stream import OrderbookStream
from app.collectors.trade_stream import TradeStream
from app.collectors.wallet_tracker import WalletTracker
from app.config import get_settings
from app.database import dispose_engine, init_db
from app.execution.position_manager import PositionManager
from app.execution.trade_executor import TradeExecutor
from app.logger import get_logger, setup_logging
from app.models import ExecutionMode
from app.notifications.whatsapp_notifier import WhatsAppNotifier
from app.pipeline import SignalPipeline

log = get_logger("main")


async def _run() -> None:
    """Supervised main loop: market discovery + trade/orderbook/wallet collectors.

    The signal pipeline (Phase 3) attaches via ``trade_stream.add_callback``.
    """
    settings = get_settings()
    log.info(
        "Starting Polymarket bot | env={} auto_execute={} kill_switch={}",
        settings.app_env,
        settings.auto_execute_enabled,
        settings.kill_switch,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    market = MarketCollector()
    # Seed the tracked-token universe before starting the streams.
    markets = []
    try:
        markets = await market.fetch_markets()
        await market.upsert_markets(markets)
    except Exception as exc:  # noqa: BLE001
        log.exception("initial market fetch failed: {}", exc)
    token_ids = market.tracked_token_ids()
    log.info("tracking {} tokens", len(token_ids))

    trades = TradeStream(token_filter=set(token_ids) or None)
    orderbook = OrderbookStream(token_ids=token_ids)
    wallets = WalletTracker()

    # Signal pipeline: detectors -> opportunity score -> alert/auto-exec branching.
    notifier = WhatsAppNotifier(settings)
    executor = TradeExecutor(mode=ExecutionMode.AUTO)
    positions = PositionManager()
    pipeline = SignalPipeline(
        settings,
        notifier=notifier,
        position_manager=positions,
        snapshot_provider=orderbook.snapshot,
        executor=executor,
    )
    pipeline.update_market_labels(markets)
    trades.add_callback(pipeline.on_trade)

    collectors = [market, trades, orderbook, wallets]
    for c in collectors:
        await c.start()

    await stop.wait()
    log.info("Shutdown signal received; stopping collectors")
    for c in collectors:
        await c.stop()
    await dispose_engine()


async def _init_db() -> None:
    log.info("Initializing database (extension, tables, hypertables)")
    await init_db()
    await dispose_engine()
    log.info("Database initialized")


async def _backtest(days: int = 30) -> None:
    from datetime import datetime, timedelta, timezone

    from app.backtesting.backtester import Backtester

    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    log.info("Backtesting from {} to {}", start.date(), end.date())
    result = await Backtester().run_from_db(start, end)
    log.info("Backtest metrics: {}", result.model_dump(exclude={"trades"}))
    await dispose_engine()


def _print_config() -> None:
    settings = get_settings()
    # SecretStr fields render as '**********' — never the raw value.
    for key, value in settings.model_dump().items():
        log.info("{} = {}", key, value)


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(prog="polymarket-bot")
    parser.add_argument(
        "command",
        choices=["run", "init-db", "config", "backtest"],
        nargs="?",
        default="run",
    )
    args = parser.parse_args()

    if args.command == "init-db":
        asyncio.run(_init_db())
    elif args.command == "config":
        _print_config()
    elif args.command == "backtest":
        asyncio.run(_backtest())
    else:
        asyncio.run(_run())


if __name__ == "__main__":
    main()
