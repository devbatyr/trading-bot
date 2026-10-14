"""Configuration for Selector service."""

from shared.config import Config


class SelectorConfig(Config):
    """Selector specific settings extending base config."""
    pass


def get_selector_config() -> SelectorConfig:
    """Return selector configuration."""
    return SelectorConfig()
