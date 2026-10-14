"""Shared library for trading platform."""

__version__ = "0.1.0"

from shared.config import Config, get_config
from shared.database import get_engine, get_sessionmaker, get_db, ensure_schema_ready
from shared.logger import get_logger, setup_logging

__all__ = [
    "Config",
    "get_config",
    "get_engine",
    "get_sessionmaker",
    "get_db",
    "ensure_schema_ready",
    "get_logger",
    "setup_logging",
]
