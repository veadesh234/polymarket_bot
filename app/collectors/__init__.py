"""Data collectors: ingest markets, trades, order books, and wallet activity.

Implemented in Phase 2. Each collector is an async component with a uniform
lifecycle (:meth:`BaseCollector.start` / :meth:`BaseCollector.stop`) so
``app.main`` can supervise them together.
"""

from __future__ import annotations

import abc
import asyncio
from typing import Any

import aiohttp
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.logger import get_logger

_http_log = get_logger("collector.http")


@retry(
    retry=retry_if_exception_type((aiohttp.ClientError, asyncio.TimeoutError)),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=0.5, max=8),
    reraise=True,
)
async def fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    params: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> Any:
    """GET ``url`` and return parsed JSON, retrying transient network errors."""
    async with session.get(
        url, params=params, timeout=aiohttp.ClientTimeout(total=timeout)
    ) as resp:
        resp.raise_for_status()
        return await resp.json()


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
