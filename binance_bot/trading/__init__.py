"""Trading module for order execution and position management."""

from .order_manager import (
    OrderManager,
    OrderResult,
    TradeSetup,
    approve_signal_and_trade,
    close_position_by_id,
)
from .position_manager import PositionManager

__all__ = [
    "OrderManager",
    "OrderResult",
    "TradeSetup",
    "PositionManager",
    "approve_signal_and_trade",
    "close_position_by_id",
]
