"""Async database engine, session management, and TimescaleDB bootstrap.

The application is async-first, so the primary engine uses ``asyncpg``. A lazily
constructed singleton engine is shared process-wide; obtain sessions via the
:func:`session_scope` async context manager.

:func:`init_db` is safe to call at startup: it enables the TimescaleDB
extension, creates all tables, and promotes the high-frequency tables to
hypertables. It is idempotent.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.logger import get_logger
from app.models import HYPERTABLES, Base

log = get_logger("database")

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Return the lazily-created process-wide async engine."""
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            echo=False,
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,
            pool_recycle=1800,
        )
        log.info("Async engine created")
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Return the cached async session factory."""
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
            class_=AsyncSession,
        )
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional session scope: commit on success, rollback on error."""
    session = get_sessionmaker()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def create_hypertables() -> None:
    """Promote high-frequency tables to TimescaleDB hypertables (idempotent)."""
    engine = get_engine()
    async with engine.begin() as conn:
        for table, time_col in HYPERTABLES.items():
            await conn.execute(
                text(
                    f"SELECT create_hypertable('{table}', '{time_col}', "
                    "if_not_exists => TRUE, migrate_data => TRUE)"
                )
            )
            log.info("Ensured hypertable for {}", table)


async def init_db(create_hypertable: bool = True) -> None:
    """Create the TimescaleDB extension, all tables, and hypertables."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
        await conn.run_sync(Base.metadata.create_all)
    log.info("Tables created")
    if create_hypertable:
        await create_hypertables()


async def dispose_engine() -> None:
    """Dispose the engine connection pool (call on graceful shutdown)."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _sessionmaker = None
        log.info("Engine disposed")
