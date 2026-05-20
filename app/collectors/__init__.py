"""Data collectors: ingest markets, trades, order books, and wallet activity.

Implemented in Phase 2. Each collector is an async component with a uniform
lifecycle (:meth:`BaseCollector.start` / :meth:`BaseCollector.stop`) so
``app.main`` can supervise them together.
"""

from __future__ import annotations

import abc
import asyncio

from app.logger import get_logger


class BaseCollector(abc.ABC):
    """Common async lifecycle for long-running collectors."""

    name: str = "collector"

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.log = get_logger(f"collector.{self.name}")

    @abc.abstractmethod
    async def run(self) -> None:
        """Main collection loop. Should check ``self._stop`` to exit cleanly."""

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self.run(), name=self.name)
        self.log.info("started")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None
        self.log.info("stopped")
