"""Configuration for LLM Filter service."""

from shared.config import Config, get_config


class LLMFilterConfig(Config):
    """LLM Filter specific settings extending base config."""
    pass


def get_llm_filter_config() -> LLMFilterConfig:
    """Return LLM filter configuration."""
    return LLMFilterConfig()
