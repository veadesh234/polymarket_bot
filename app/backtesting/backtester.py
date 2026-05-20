"""Event-driven backtester (Phase 8).

Replays stored ``trades`` and ``orderbook_snapshots`` chronologically through the
exact same signal -> opportunity-score -> sizing pipeline used live, then scores
the would-be trades against resolved market outcomes. Reuses the production
detectors so backtest and live results stay consistent.
"""

from __future__ import annotations

from datetime import datetime

from app.logger import get_logger

log = get_logger("backtester")


class Backtester:
    async def run(self, start: datetime, end: datetime) -> dict:
        """Replay history in ``[start, end]`` and return performance metrics."""
        raise NotImplementedError("Backtester is implemented in Phase 8")
