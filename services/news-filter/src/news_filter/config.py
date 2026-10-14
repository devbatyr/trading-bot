"""Configuration for News Filter service."""

from shared.config import Config


class NewsFilterConfig(Config):
    """News Filter specific settings extending base config."""
    pass


def get_news_filter_config() -> NewsFilterConfig:
    """Return news filter configuration."""
    return NewsFilterConfig()
