"""Order executor service entry point."""

import asyncio
import signal

from shared.config import get_config
from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import (
    get_rabbitmq_client,
    QUEUE_SIGNAL_APPROVED,
    QUEUE_POSITION_CLOSE,
)

from order_executor.consumer import handle_signal_approved, handle_close_request

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Order Executor Service")

    # Initialize database
    init_db()

    # Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # Subscribe to queues
    await mq_client.subscribe(
        QUEUE_SIGNAL_APPROVED,
        lambda body: handle_signal_approved(body, mq_client),
    )
    await mq_client.subscribe(
        QUEUE_POSITION_CLOSE,
        lambda body: handle_close_request(body, mq_client),
    )

    # Setup shutdown handlers
    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("Service started, waiting for orders")
        await shutdown_event.wait()

    except Exception as e:
        logger.error("Service error", error=str(e))
        raise

    finally:
        logger.info("Shutting down...")
        await mq_client.close()
        logger.info("Service stopped")


if __name__ == "__main__":
    asyncio.run(main())
