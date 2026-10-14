"""Signal tracker service entry point."""

import asyncio
import signal
from functools import partial

from shared.config import get_config
from shared.database import ensure_schema_ready
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_TRIGGER_RESOLVE

from signal_tracker.consumer import handle_resolve_trigger

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Signal Tracker Service")

    # Initialize database
    ensure_schema_ready()

    # Start Prometheus metrics server (TASK-5.6)
    from shared.metrics import start_service_metrics
    start_service_metrics(8013)

    # Backfill decision quadrants if any missing (TASK-4.2)
    try:
        from signal_tracker.feedback import FeedbackLoopService
        backfilled = FeedbackLoopService.backfill_all_quadrants()
        logger.info("Feedback quadrant startup backfill completed", backfilled=backfilled)
    except Exception as e:
        logger.warning("Feedback quadrant backfill failed", error=str(e))

    # Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # Subscribe to trigger queue
    await mq_client.subscribe(
        QUEUE_TRIGGER_RESOLVE,
        lambda body: handle_resolve_trigger(body, mq_client),
    )

    # Setup shutdown handlers
    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("Service started, waiting for triggers")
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
