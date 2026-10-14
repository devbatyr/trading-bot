"""RabbitMQ consumer for signal tracker."""

import asyncio
from typing import Any

from shared.events import SignalsResolvedEvent
from shared.logger import get_logger
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNALS_RESOLVED

from signal_tracker.resolver import SignalResolver

logger = get_logger(__name__)


async def handle_resolve_trigger(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Handle resolution trigger event."""
    logger.info("Received resolution trigger")

    try:
        resolver = SignalResolver()
        results = await asyncio.to_thread(resolver.resolve_all)

        if results:
            # Count outcomes
            tp_hit = sum(1 for r in results if r.outcome == "tp_hit")
            sl_hit = sum(1 for r in results if r.outcome == "sl_hit")
            neutral = len(results) - tp_hit - sl_hit

            # Publish summary event
            event = SignalsResolvedEvent(
                resolved_count=len(results),
                tp_hit=tp_hit,
                sl_hit=sl_hit,
                neutral=neutral,
            )

            await mq_client.publish(ROUTING_KEY_SIGNALS_RESOLVED, event)
            logger.info(
                "Signals resolved and published",
                count=len(results),
                tp=tp_hit,
                sl=sl_hit,
            )

    except Exception as e:
        logger.error("Failed to handle resolve trigger", error=str(e))
