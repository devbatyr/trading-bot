"""Configuration management using Pydantic Settings."""

import os
from enum import Enum
from pathlib import Path
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class TradingMode(str, Enum):
    """Trading mode options."""
    APPROVAL = "APPROVAL"  # All trades require approval
    SEMI = "SEMI"          # Low risk auto, high risk requires approval
    AUTO = "AUTO"          # Fully automatic


class Config(BaseSettings):
    """Application configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Binance API
    binance_api_key: str = Field(..., description="Binance API Key")
    binance_api_secret: str = Field(..., description="Binance API Secret")
    binance_testnet: bool = Field(default=True, description="Use Binance Testnet")
    binance_futures: bool = Field(default=True, description="Use Futures instead of Spot")

    # Trading Settings
    trading_mode: TradingMode = Field(default=TradingMode.APPROVAL, description="Trading mode")
    max_positions: int = Field(default=5, ge=1, le=20, description="Max concurrent positions")
    risk_per_trade: float = Field(default=0.02, ge=0.001, le=0.5, description="Risk per trade (0.02 = 2%)")
    default_stop_loss: float = Field(default=0.05, ge=0.001, le=0.5, description="Default stop loss %")
    default_take_profit: float = Field(default=0.10, ge=0.001, le=1.0, description="Default take profit %")
    leverage: int = Field(default=3, ge=1, le=125, description="Futures leverage")
    dry_run: bool = Field(default=True, description="Dry run mode (no real orders)")
    paper_balance: float = Field(default=10_000.0, ge=0, description="Simulated balance for dry run")

    # News (Google News RSS + VADER)
    news_enabled: bool = Field(default=True, description="Enable news filtering")

    # Analysis Settings
    timeframe: str = Field(default="15m", description="Default timeframe for analysis")
    min_volume_24h: float = Field(default=1_000_000, ge=0, description="Minimum 24h volume in USD")
    symbols_whitelist: List[str] = Field(default=[], description="Whitelisted symbols")
    symbols_blacklist: List[str] = Field(default=[], description="Blacklisted symbols")

    # Multi-Timeframe Settings
    higher_tf_timeframes: List[str] = Field(default=["1h", "4h"], description="Higher timeframes for confirmation")
    higher_tf_alignment_boost: float = Field(default=15.0, description="Confidence boost when higher TF aligns")
    higher_tf_conflict_penalty: float = Field(default=25.0, description="Confidence penalty when higher TF conflicts")
    min_higher_tf_candles: int = Field(default=50, description="Minimum candles required for higher TF analysis")

    # Funding Rate Settings
    funding_threshold: float = Field(default=0.0001, description="Funding rate significance threshold (0.01%)")
    funding_extreme_threshold: float = Field(default=0.0005, description="Extreme funding rate threshold (0.05%)")
    funding_adjustment_normal: float = Field(default=10.0, description="Confidence adjustment for significant funding")
    funding_adjustment_extreme: float = Field(default=20.0, description="Confidence adjustment for extreme funding")

    # Open Interest Settings
    oi_analysis_enabled: bool = Field(default=True, description="Enable Open Interest analysis")
    oi_significant_change: float = Field(default=0.05, description="OI change considered significant (5%)")
    oi_confidence_boost: float = Field(default=10.0, description="Confidence boost for OI confirmation")

    # Liquidation Settings
    liquidation_analysis_enabled: bool = Field(default=True, description="Enable liquidation heatmap analysis")
    liquidation_threshold_usd: float = Field(default=100000, description="Liquidation cluster threshold ($100k)")

    # Signal Tracking
    signal_tracking_window_hours: int = Field(default=4, ge=1, le=48, description="Hours to track signal outcome")

    # Daemon / Scheduler
    scan_interval_minutes: int = Field(default=15, ge=1, le=1440, description="Daemon market scan interval (minutes)")
    resolve_interval_minutes: int = Field(default=30, ge=1, le=1440, description="Daemon signal resolution interval (minutes)")

    # Telegram
    telegram_enabled: bool = Field(default=False, description="Enable Telegram notifications")
    telegram_bot_token: str = Field(default="", description="Telegram bot token")
    telegram_chat_id: str = Field(default="", description="Telegram chat ID for notifications")

    # Database
    database_url: str = Field(default="sqlite:///./data/trading_bot.db", description="Database URL")

    # Logging
    log_level: str = Field(default="INFO", description="Log level")

    @field_validator("timeframe")
    @classmethod
    def validate_timeframe(cls, v: str) -> str:
        """Validate timeframe format."""
        valid_timeframes = ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"]
        if v not in valid_timeframes:
            raise ValueError(f"Invalid timeframe. Must be one of: {', '.join(valid_timeframes)}")
        return v

    @property
    def is_production(self) -> bool:
        """Check if running in production mode."""
        return not self.dry_run and not self.binance_testnet

    def ensure_directories(self) -> None:
        """Ensure required directories exist."""
        # Extract directory from database_url
        if self.database_url.startswith("sqlite:///"):
            db_path = self.database_url.replace("sqlite:///", "")
            if db_path.startswith("./"):
                db_path = db_path[2:]
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)


# Global config instance
_config: Optional[Config] = None


def get_config() -> Config:
    """Get or create global config instance."""
    global _config
    if _config is None:
        _config = Config()
        _config.ensure_directories()
    return _config


def reload_config() -> Config:
    """Reload configuration from environment."""
    global _config
    _config = Config()
    _config.ensure_directories()
    return _config