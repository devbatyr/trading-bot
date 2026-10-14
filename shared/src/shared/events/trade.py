"""Trade-related events."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import Field

from shared.events.base import BaseEvent


class TradeExecutedEvent(BaseEvent):
    """Emitted when a trade is executed."""

    event_type: Literal["trade.executed"] = "trade.executed"

    trade_id: int
    signal_id: int
    symbol: str
    direction: str

    entry_price: float
    entry_quantity: float
    leverage: int

    stop_loss_price: float
    take_profit_price: float

    executed_at: datetime = Field(default_factory=datetime.utcnow)


class TradeClosedEvent(BaseEvent):
    """Emitted when a trade is closed."""

    event_type: Literal["trade.closed"] = "trade.closed"

    trade_id: int
    signal_id: Optional[int] = None  # None only for trades opened without a signal
    symbol: str

    exit_price: float
    realized_pnl: float
    realized_pnl_percent: float

    close_reason: Optional[str] = None
    manually_closed: bool = False
    closed_by_user_id: Optional[int] = None

    closed_at: datetime = Field(default_factory=datetime.utcnow)


class PositionUpdateEvent(BaseEvent):
    """Periodic position update."""

    event_type: Literal["position.update"] = "position.update"

    trade_id: int
    symbol: str
    current_price: float
    unrealized_pnl: float
    unrealized_pnl_percent: float

    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ClosePositionRequest(BaseEvent):
    """Request to close a position."""

    event_type: Literal["position.close_request"] = "position.close_request"

    trade_id: int
    requested_by: str = "api"
    reason: Optional[str] = None
    telegram_user_id: Optional[int] = None
    telegram_username: Optional[str] = None
    manually_closed: bool = True
