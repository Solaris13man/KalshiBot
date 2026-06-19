"""Application configuration, loaded from environment via pydantic-settings.

Non-secret operational/strategy/risk settings live here. The RSA private key
itself is handled separately in :mod:`kalshi_bot.secrets` so it is only ever
decoded in memory.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Typed settings sourced from environment variables (and ``.env`` locally)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Kalshi -----------------------------------------------------------
    kalshi_key_id: str = Field(default="", alias="KALSHI_KEY_ID")
    kalshi_api_base: str = Field(
        default="https://api.elections.kalshi.com/trade-api/v2",
        alias="KALSHI_API_BASE",
    )
    kalshi_fee_coefficient: float = Field(default=0.07, alias="KALSHI_FEE_COEFFICIENT")

    # --- Supabase ---------------------------------------------------------
    supabase_url: str = Field(default="", alias="SUPABASE_URL")
    supabase_service_key: str = Field(default="", alias="SUPABASE_SERVICE_KEY")

    # --- Ops --------------------------------------------------------------
    healthcheck_url: str = Field(default="", alias="HEALTHCHECK_URL")
    live_trading_enabled: bool = Field(default=False, alias="LIVE_TRADING_ENABLED")
    tz: str = Field(default="America/New_York", alias="TZ")

    # --- Strategy / risk --------------------------------------------------
    target_cities: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["NYC"], alias="TARGET_CITIES"
    )
    max_position_per_market: float = Field(default=10.0, alias="MAX_POSITION_PER_MARKET")
    max_concurrent_deployed: float = Field(default=120.0, alias="MAX_CONCURRENT_DEPLOYED")
    max_daily_loss: float = Field(default=20.0, alias="MAX_DAILY_LOSS")
    min_net_edge: float = Field(default=0.08, alias="MIN_NET_EDGE")
    kill_switch_file: str = Field(
        default="/opt/kalshi-bot/KILL", alias="KILL_SWITCH_FILE"
    )

    @field_validator("target_cities", mode="before")
    @classmethod
    def _split_cities(cls, v: object) -> object:
        """Accept a comma-separated string (``NYC,Chicago,Austin``)."""
        if isinstance(v, str):
            return [c.strip() for c in v.split(",") if c.strip()]
        return v

    @field_validator("live_trading_enabled", mode="before")
    @classmethod
    def _strict_live_switch(cls, v: object) -> bool:
        """Only the exact string ``true`` (any case) enables live trading.

        Anything else — empty, ``1``, ``yes``, typos — is treated as *off*.
        This is the master safety switch (spec §4): default to dry-run.
        """
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() == "true"


_settings: Settings | None = None


def get_settings(reload: bool = False) -> Settings:
    """Return a cached :class:`Settings` instance."""
    global _settings
    if _settings is None or reload:
        _settings = Settings()
    return _settings
