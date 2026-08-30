"""Event schemas for RabbitMQ messaging."""

from shared.events.signal import (
    SignalCreatedEvent,
    SignalApprovedEvent,
    SignalRejectedEvent,
    SignalsResolvedEvent,
)
from shared.events.trade import (
    TradeExecutedEvent,
    TradeClosedEvent,
    PositionUpdateEvent,
)
from shared.events.base import BaseEvent

__all__ = [
    "BaseEvent",
    "SignalCreatedEvent",
    "SignalApprovedEvent",
    "SignalRejectedEvent",
    "SignalsResolvedEvent",
    "TradeExecutedEvent",
    "TradeClosedEvent",
    "PositionUpdateEvent",
]
