"""Signal generator service entry point."""

import asyncio
import signal
import sys

from shared.config import get_config
from shared.database import ensure_schema_ready
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_TRIGGER_SCAN, QUEUE_MODE_CHANGED

from signal_generator.scheduler import SignalScheduler
from signal_generator.session import TradingSessionManager

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Signal Generator Service")

    # Initialize database
    ensure_schema_ready()

    # Start Prometheus metrics server (TASK-5.6)
    from shared.metrics import start_service_metrics
    start_service_metrics(8011)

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

        # Subscribe to mode change events
        session_mgr = TradingSessionManager()

        async def handle_mode_changed(body):
            mode = body.get("mode")
            source = body.get("source", "api")
            until_str = body.get("override_until")
            from datetime import datetime
            until = datetime.fromisoformat(until_str) if until_str else None
            session_mgr.set_manual_override(mode, source, until)
            logger.info("Mode changed via MQ", mode=mode, source=source)

        await mq_client.subscribe(
            QUEUE_MODE_CHANGED,
            handle_mode_changed,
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
        await scheduler.shutdown()
        await mq_client.close()
        logger.info("Service stopped")


if __name__ == "__main__":
    asyncio.run(main())
