"""Selector service entry point."""

import asyncio
import signal

from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_SIGNAL_SCORED

from selector.config import get_selector_config
from selector.consumer import handle_scored_signal, MODEL_VERSION

logger = get_logger(__name__)


async def main() -> None:
    """Main entry point for selector service."""
    config = get_selector_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Selector Service", model_version=MODEL_VERSION)

    init_db()
    logger.info("Database initialized")

    from shared.metrics import start_service_metrics
    start_service_metrics(8016)

    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    await mq_client.subscribe(
        QUEUE_SIGNAL_SCORED,
        lambda body: handle_scored_signal(body, mq_client),
    )
    logger.info("Subscribed to scored signals queue", queue=QUEUE_SIGNAL_SCORED)

    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("Selector service ready (stub: selecting every candidate)")
        await shutdown_event.wait()
    finally:
        logger.info("Shutting down Selector service...")
        await mq_client.close()
        logger.info("Selector service stopped")


if __name__ == "__main__":
    asyncio.run(main())
