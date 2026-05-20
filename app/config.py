"""Typed, validated application configuration.

All runtime configuration is sourced from environment variables (optionally via a
local ``.env`` file) and validated with ``pydantic-settings``. Import the cached
singleton via :func:`get_settings` everywhere rather than re-reading the
environment, so the whole process shares one validated config object.

Design notes
------------
* Secrets (private key, auth tokens) are wrapped in :class:`~pydantic.SecretStr`
  so they are never accidentally logged or serialized in plain text.
* The opportunity-score weights live here (not hard-coded in the scorer) and are
  validated to sum to ~1.0 so a misconfigured weight set fails fast at startup.
* ``database_url`` is expected to be an async (asyncpg) DSN; a sync (psycopg2)
  variant is derived on demand for Alembic / DDL that needs a blocking driver.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import (
    Field,
    SecretStr,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Strongly-typed application settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ app
    app_env: Literal["dev", "staging", "prod"] = "dev"
    log_level: str = "INFO"
    log_file: str | None = "logs/polymarket_bot.log"
    # FastAPI monitoring dashboard (optional)
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # ---------------------------------------------------------- polymarket
    polymarket_api_key: str = ""
    polymarket_api_secret: str = ""
    polymarket_api_passphrase: str = ""
    clob_api_url: str = "https://clob.polymarket.com"
    gamma_api_url: str = "https://gamma-api.polymarket.com"
    data_api_url: str = "https://data-api.polymarket.com"
    # 0 = EOA, 1 = email/magic, 2 = browser wallet proxy. See py-clob-client docs.
    polymarket_signature_type: int = 0
    polymarket_funder_address: str = ""

    # --------------------------------------------------------- wallet/chain
    wallet_private_key: SecretStr = SecretStr("")
    polygon_rpc_url: str = "https://polygon-rpc.com"
    chain_id: int = 137
    # USDC.e (bridged) on Polygon — Polymarket settlement collateral.
    usdc_address: str = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"
    # Minimum native gas balance (POL/MATIC) required before we attempt a tx.
    min_gas_balance: float = 0.5
    max_gas_price_gwei: float = 500.0

    # --------------------------------------------------------------- twilio
    twilio_account_sid: str = ""
    twilio_auth_token: SecretStr = SecretStr("")
    twilio_whatsapp_from: str = ""  # e.g. "whatsapp:+14155238886"
    twilio_whatsapp_to: str = ""  # e.g. "whatsapp:+1XXXXXXXXXX"

    # ------------------------------------------------------------- datastore
    database_url: str = (
        "postgresql+asyncpg://polymarket:polymarket@localhost:5432/polymarket"
    )
    redis_url: str | None = "redis://localhost:6379/0"

    # ---------------------------------------------------- auto-execution
    auto_execute_enabled: bool = False
    auto_execute_threshold: float = Field(0.85, ge=0.0, le=1.0)
    max_auto_execute_size_usd: float = Field(250.0, gt=0.0)

    # ---------------------------------------------------------- collectors
    market_poll_interval_sec: int = 300
    gamma_page_limit: int = 100
    gamma_max_pages: int = 20
    # Comma-separated tag slugs to keep (empty = all active markets).
    tracked_tags: str = ""
    # Comma-separated keywords matched against the question as a fallback.
    tracked_keywords: str = ""
    clob_ws_url: str = "wss://ws-subscription-clob.polymarket.com/ws/market"
    orderbook_snapshot_interval_sec: int = 5
    ws_max_reconnect_backoff_sec: float = 30.0
    trade_poll_interval_sec: int = 3
    trade_poll_limit: int = 500
    wallet_refresh_interval_sec: int = 600
    smart_wallet_min_trades: int = 20
    smart_wallet_score_threshold: float = Field(0.65, ge=0.0, le=1.0)

    # ----------------------------------------------------- signal thresholds
    whale_notional_usd: float = 10_000.0
    whale_share_count: float = 100_000.0
    # Threshold-multiple at which a whale's score saturates to 1.0 (1x => 0.5).
    whale_full_multiple: float = 2.0
    momentum_fast_window_sec: int = 120
    momentum_slow_window_sec: int = 900
    momentum_price_move: float = Field(0.045, gt=0.0, lt=1.0)  # 4.5 pp
    momentum_volume_multiple: float = 3.0
    # Move (as a multiple of momentum_price_move) at which the score saturates.
    momentum_full_move_multiple: float = 2.0
    orderbook_depth_levels: int = 5
    ewma_halflife_sec: float = 60.0
    fair_value_trade_lookback_sec: int = 600
    fair_value_min_trades: int = 5

    alert_score_threshold: float = Field(0.60, ge=0.0, le=1.0)
    # Edge (|fair_value - price|) at which the fair-value signal saturates to 1.0.
    fair_value_edge_scale: float = Field(0.10, gt=0.0, le=1.0)
    # Minimum seconds between alerts for the same token (anti-spam).
    alert_cooldown_sec: int = 300
    # A semi-automated alert older than this can no longer be confirmed.
    confirmation_expiry_sec: int = 900

    # ------------------------------------------- opportunity score weights
    weight_whale: float = 0.30
    weight_smart_wallet: float = 0.25
    weight_momentum: float = 0.20
    weight_orderbook: float = 0.15
    weight_fair_value: float = 0.10

    # ------------------------------------------------------- risk management
    bankroll_usd: float = Field(10_000.0, gt=0.0)
    max_pct_capital_per_trade: float = Field(0.05, gt=0.0, le=1.0)
    kelly_fraction: float = Field(0.5, gt=0.0, le=1.0)  # fractional Kelly multiplier
    max_daily_loss_usd: float = Field(1_000.0, gt=0.0)
    max_concurrent_positions: int = Field(10, gt=0)
    min_liquidity_usd: float = 500.0
    loss_cooldown_sec: int = 1_800
    slippage_tolerance: float = Field(0.02, gt=0.0, lt=1.0)  # 2%

    # ------------------------------------------------------------- execution
    order_poll_interval_sec: float = 1.0
    order_poll_timeout_sec: float = 30.0
    price_tick_size: float = 0.001

    # ----------------------------------- auto-execution circuit breaker
    auto_execute_max_daily_loss_usd: float = Field(300.0, gt=0.0)
    auto_execute_max_trades_per_day: int = Field(5, gt=0)

    # ----------------------------------------------------------- kill switch
    kill_switch: bool = False

    # --------------------------------------------------------- validators
    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        valid = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in valid:
            raise ValueError(f"log_level must be one of {sorted(valid)}")
        return upper

    @model_validator(mode="after")
    def _validate_score_weights(self) -> "Settings":
        total = (
            self.weight_whale
            + self.weight_smart_wallet
            + self.weight_momentum
            + self.weight_orderbook
            + self.weight_fair_value
        )
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                f"Opportunity score weights must sum to 1.0 (got {total:.6f})"
            )
        return self

    @model_validator(mode="after")
    def _validate_auto_execute(self) -> "Settings":
        if (
            self.auto_execute_enabled
            and self.wallet_private_key.get_secret_value() == ""
        ):
            raise ValueError(
                "auto_execute_enabled=True requires WALLET_PRIVATE_KEY to be set"
            )
        return self

    # --------------------------------------------------------- properties
    @computed_field  # type: ignore[misc]
    @property
    def database_url_sync(self) -> str:
        """Blocking (psycopg2) DSN derived from the async ``database_url``.

        Used by Alembic migrations and the synchronous TimescaleDB DDL helper.
        """
        return self.database_url.replace("+asyncpg", "+psycopg2")

    @staticmethod
    def _csv_list(raw: str) -> list[str]:
        return [s.strip().lower() for s in raw.split(",") if s.strip()]

    @property
    def tracked_tags_list(self) -> list[str]:
        return self._csv_list(self.tracked_tags)

    @property
    def tracked_keywords_list(self) -> list[str]:
        return self._csv_list(self.tracked_keywords)

    @property
    def score_weights(self) -> dict[str, float]:
        """Opportunity-score component weights keyed by signal name."""
        return {
            "whale": self.weight_whale,
            "smart_wallet": self.weight_smart_wallet,
            "momentum": self.weight_momentum,
            "orderbook": self.weight_orderbook,
            "fair_value": self.weight_fair_value,
        }

    @property
    def is_production(self) -> bool:
        return self.app_env == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide cached :class:`Settings` singleton."""
    return Settings()
