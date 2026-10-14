"""News-Filter service entry point."""

import asyncio
import signal

from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_SIGNAL_RAW

from news_filter.config import get_news_filter_config
from news_filter.consumer import handle_raw_signal

logger = get_logger(__name__)


async def main() -> None:
    """Main entry point for news-filter service."""
    config = get_news_filter_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting News-Filter Service (pass-through, no news model connected)")

    init_db()
    logger.info("Database initialized")

    from shared.metrics import start_service_metrics
    start_service_metrics(8015)

    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    await mq_client.subscribe(
        QUEUE_SIGNAL_RAW,
        lambda body: handle_raw_signal(body, mq_client),
    )
    logger.info("Subscribed to raw signals queue", queue=QUEUE_SIGNAL_RAW)

    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("News-Filter service ready, listening for signals")
        await shutdown_event.wait()
    finally:
        logger.info("Shutting down News-Filter service...")
        await mq_client.close()
        logger.info("News-Filter service stopped")


if __name__ == "__main__":
    asyncio.run(main())
