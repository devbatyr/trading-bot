"""Signal generator service entry point."""

import asyncio
import signal
import sys

from shared.config import get_config
from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_TRIGGER_SCAN

from signal_generator.scheduler import SignalScheduler

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Signal Generator Service")

    # Initialize database
    init_db()

    # Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # Create and start scheduler
    scheduler = SignalScheduler(mq_client)

    # Setup shutdown handlers
    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        # Start scheduler
        scheduler.start()

        # Subscribe to manual scan triggers
        await mq_client.subscribe(
            QUEUE_TRIGGER_SCAN,
            lambda body: scheduler.scan_now(),
        )
        logger.info("Service started successfully")

        # Wait for shutdown signal
        await shutdown_event.wait()

    except Exception as e:
        logger.error("Service error", error=str(e))
        raise

    finally:
        # Cleanup
        logger.info("Shutting down...")
        scheduler.shutdown()
        await mq_client.close()
        logger.info("Service stopped")


if __name__ == "__main__":
    asyncio.run(main())
