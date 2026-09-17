"""RabbitMQ publisher for API Gateway."""

import asyncio
from typing import Optional

from shared.events import SignalApprovedEvent, SignalRejectedEvent, TriggerScanEvent, ClosePositionRequest, ModeChangedEvent
from shared.logger import get_logger
from shared.mq import RabbitMQClient
from shared.mq.constants import (
    ROUTING_KEY_SIGNAL_APPROVED,
    ROUTING_KEY_SIGNAL_REJECTED,
    ROUTING_KEY_TRIGGER_SCAN,
    ROUTING_KEY_POSITION_CLOSE,
    ROUTING_KEY_MODE_CHANGED,
)

logger = get_logger(__name__)

# Global client
_mq_client: Optional[RabbitMQClient] = None


async def get_mq_client() -> RabbitMQClient:
    """Get or create RabbitMQ client."""
    global _mq_client
    if _mq_client is None:
        _mq_client = RabbitMQClient()
        await _mq_client.connect()
        await _mq_client.setup_queues()
    return _mq_client


async def publish_signal_approved(
    signal_id: int,
    telegram_user_id: Optional[int] = None,
    telegram_username: Optional[str] = None,
    reaction_time_seconds: Optional[int] = None,
) -> None:
    """Publish signal approved event with audit metadata."""
    client = await get_mq_client()
    event = SignalApprovedEvent(
        signal_id=signal_id,
        telegram_user_id=telegram_user_id,
        telegram_username=telegram_username,
        reaction_time_seconds=reaction_time_seconds,
    )
    await client.publish(ROUTING_KEY_SIGNAL_APPROVED, event)
    logger.info("Published signal approved", signal_id=signal_id, user_id=telegram_user_id)


async def publish_signal_rejected(
    signal_id: int,
    reject_reason: Optional[str] = None,
    telegram_user_id: Optional[int] = None,
    telegram_username: Optional[str] = None,
    reaction_time_seconds: Optional[int] = None,
) -> None:
    """Publish signal rejected event with audit metadata."""
    client = await get_mq_client()
    event = SignalRejectedEvent(
        signal_id=signal_id,
        reject_reason=reject_reason,
        telegram_user_id=telegram_user_id,
        telegram_username=telegram_username,
        reaction_time_seconds=reaction_time_seconds,
    )
    await client.publish(ROUTING_KEY_SIGNAL_REJECTED, event)
    logger.info("Published signal rejected", signal_id=signal_id, reason=reject_reason, user_id=telegram_user_id)


async def publish_trigger_scan(triggered_by: str = "api") -> None:
    """Publish a scan trigger to signal-generator."""
    client = await get_mq_client()
    event = TriggerScanEvent(triggered_by=triggered_by)
    await client.publish(ROUTING_KEY_TRIGGER_SCAN, event)
    logger.info("Published scan trigger", triggered_by=triggered_by)


async def publish_close_request(
    trade_id: int,
    requested_by: str = "api",
    reason: Optional[str] = None,
    telegram_user_id: Optional[int] = None,
    telegram_username: Optional[str] = None,
) -> None:
    """Publish a close-position request to order-executor with audit info."""
    client = await get_mq_client()
    event = ClosePositionRequest(
        trade_id=trade_id,
        requested_by=requested_by,
        reason=reason,
        telegram_user_id=telegram_user_id,
        telegram_username=telegram_username,
        manually_closed=True,
    )
    await client.publish(ROUTING_KEY_POSITION_CLOSE, event)
    logger.info("Published close request", trade_id=trade_id, reason=reason, user_id=telegram_user_id)


async def publish_mode_changed(mode: str, source: str, override_until=None) -> None:
    """Publish a mode changed event."""
    client = await get_mq_client()
    event = ModeChangedEvent(mode=mode, source=source, override_until=override_until)
    await client.publish(ROUTING_KEY_MODE_CHANGED, event)
    logger.info("Published mode changed", mode=mode, source=source)
