"""Centralized logging configuration built on Loguru.

Call :func:`setup_logging` once at process start (done in ``app.main``). Library
modules should obtain a contextual logger via :func:`get_logger` which binds a
``module`` field used by the structured sink.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from loguru import logger

from app.config import get_settings

_CONFIGURED = False

_CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[module]}</cyan> | "
    "<level>{message}</level>"
)


def setup_logging(level: str | None = None) -> None:
    """Configure global Loguru sinks. Idempotent.

    A console sink (human-readable, colorized) plus an optional rotating file
    sink (JSON-serialized for ingestion by log tooling) are installed.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return

    settings = get_settings()
    log_level = (level or settings.log_level).upper()

    logger.remove()
    logger.configure(extra={"module": "app"})

    logger.add(
        sys.stderr,
        level=log_level,
        format=_CONSOLE_FORMAT,
        backtrace=False,
        diagnose=settings.app_env != "prod",
        enqueue=True,
    )

    if settings.log_file:
        log_path = Path(settings.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            str(log_path),
            level=log_level,
            rotation="100 MB",
            retention="14 days",
            compression="gz",
            serialize=True,  # structured JSON lines
            enqueue=True,
            backtrace=False,
            diagnose=False,
        )

    _CONFIGURED = True
    logger.bind(module="logger").info("Logging configured at level {}", log_level)


def get_logger(module: str, **context: Any) -> "logger.__class__":  # type: ignore[name-defined]
    """Return a Loguru logger bound to ``module`` and optional context fields."""
    if not _CONFIGURED:
        setup_logging()
    return logger.bind(module=module, **context)
