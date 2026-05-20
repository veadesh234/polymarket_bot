"""Shared pytest fixtures.

Settings are cached via ``functools.lru_cache``; clear the cache around each test
so tests that mutate the environment don't leak a stale singleton.
"""

from __future__ import annotations

import pytest

from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def settings() -> Settings:
    """A clean Settings instance built from defaults (ignores any .env)."""
    return Settings(_env_file=None)
