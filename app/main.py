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

from app.config import get_settings
from app.database import dispose_engine, init_db
from app.logger import get_logger, setup_logging

log = get_logger("main")


async def _run() -> None:
    """Supervised main loop. Collectors/signals are attached in later phases."""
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

    # Phase 2+: instantiate and start collectors and the signal pipeline here.
    log.warning("Collector/signal pipeline not yet wired (Phase 2+). Idling.")

    await stop.wait()
    log.info("Shutdown signal received; stopping")
    await dispose_engine()


async def _init_db() -> None:
    log.info("Initializing database (extension, tables, hypertables)")
    await init_db()
    await dispose_engine()
    log.info("Database initialized")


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
        choices=["run", "init-db", "config"],
        nargs="?",
        default="run",
    )
    args = parser.parse_args()

    if args.command == "init-db":
        asyncio.run(_init_db())
    elif args.command == "config":
        _print_config()
    else:
        asyncio.run(_run())


if __name__ == "__main__":
    main()
