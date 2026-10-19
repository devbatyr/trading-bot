"""Service-specific configuration."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceConfig(BaseSettings):
    """Signal generator service configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Scanning settings
    scan_interval_minutes: int = 15
    resolve_interval_minutes: int = 30
    signal_tracking_window_hours: int = 4
    min_confidence: float = 77.8

    # Timeframes for analysis
    primary_timeframe: str = "15m"
    higher_timeframes: list[str] = ["1h", "4h"]

    # Market filters
    min_volume_24h: float = 1_000_000
    max_symbols_to_scan: int = 50
    watchlist: list[str] = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

    # Confluence and Risk
    min_confluence: int = 4
    min_risk_reward: float = 2.0

    # Confidence adjustments
    higher_tf_alignment_boost: float = 15.0
    higher_tf_conflict_penalty: float = 25.0
    funding_threshold: float = 0.0001
    funding_extreme_threshold: float = 0.0005

    # Market structure scoring
    market_structure_bonus: float = 10.0
    liquidation_washout_bonus: float = 15.0
    oi_funding_combo_bonus: float = 10.0
    btc_correlation_penalty: float = 10.0
    btc_correlation_high_threshold: float = 0.7
    btc_correlation_medium_threshold: float = 0.3
    swing_window: int = 50

    # Replay (historical candidate generation)
    replay_data_dir: str = "~/trading-bot-data/replay"


service_config = ServiceConfig()
