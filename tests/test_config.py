from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_defaults_load_and_weights_sum_to_one(settings: Settings):
    assert abs(sum(settings.score_weights.values()) - 1.0) < 1e-9
    assert settings.app_env == "dev"
    assert settings.auto_execute_enabled is False


def test_invalid_score_weights_raise():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, weight_whale=0.9)  # makes the sum != 1.0


def test_auto_execute_requires_private_key():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, auto_execute_enabled=True, wallet_private_key="")


def test_auto_execute_ok_with_private_key():
    s = Settings(_env_file=None, auto_execute_enabled=True, wallet_private_key="0xabc")
    assert s.auto_execute_enabled is True
    # Secret is never rendered in the model dump.
    assert s.model_dump()["wallet_private_key"] != "0xabc"


def test_log_level_normalized():
    s = Settings(_env_file=None, log_level="debug")
    assert s.log_level == "DEBUG"


def test_database_url_sync_derivation(settings: Settings):
    assert "+asyncpg" in settings.database_url
    assert "+psycopg2" in settings.database_url_sync
    assert "+asyncpg" not in settings.database_url_sync


def test_threshold_bounds():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, auto_execute_threshold=1.5)
