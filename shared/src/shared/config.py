"""Configuration management using Pydantic Settings."""

from functools import lru_cache
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    """Application configuration from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = "postgresql://user:pass@localhost:5432/binance_bot"

    # RabbitMQ
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Binance API
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_testnet: bool = False

    # Trading settings
    dry_run: bool = True
    paper_balance: float = 10000.0
    risk_per_trade: float = 0.02
    leverage: int = 3
    max_positions: int = 5
    timeframe: str = "15m"
    min_volume_24h: float = 1_000_000

    # Signal analysis
    higher_tf_alignment_boost: float = 15.0
    higher_tf_conflict_penalty: float = 25.0
    funding_threshold: float = 0.0001
    funding_extreme_threshold: float = 0.0005
    signal_tracking_window_hours: int = 4

    # Scheduler intervals
    scan_interval_minutes: int = 15
    resolve_interval_minutes: int = 30

    # Trading session (UTC+5, Almaty)
    trading_session_start: str = "09:00"
    trading_session_end: str = "18:00"
    trading_timezone: str = "Asia/Almaty"
    quiet_mode_collect_data: bool = True

    # Telegram
    telegram_enabled: bool = False
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None

    # API Gateway
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    # Base URL for services to reach the API Gateway (e.g. telegram-bot)
    api_base_url: str = "http://localhost:8000"

    # Emergency manual approve/reject through api-gateway (403 unless enabled)
    manual_override_enabled: bool = False

    # Logging
    log_level: str = "INFO"
    json_logs: bool = False

    # LLM Filter & Ollama
    llm_enabled: bool = True
    ollama_url: str = "http://192.168.1.20:11434"
    llm_model: str = "qwen3.5:9b"
    llm_timeout_seconds: float = 15.0
    llm_cache_ttl_seconds: int = 1800  # 30 min
    llm_min_grade_for_telegram: str = "B"  # Allow A and B (C in digest or omitted)


@lru_cache()
def get_config() -> Config:
    """Get cached configuration instance."""
    return Config()


def reload_config() -> Config:
    """Force reload configuration from environment."""
    get_config.cache_clear()
    return get_config()
