"""Order executor service entry point."""

import asyncio
import signal

from shared.config import get_config
from shared.database import ensure_schema_ready, get_db
from shared.logger import get_logger, setup_logging
from shared.models import ExecutedTrade, TradeStatus
from shared.mq import (
    get_rabbitmq_client,
    QUEUE_SIGNAL_SELECTED,
    QUEUE_POSITION_CLOSE,
)

from order_executor.consumer import EXECUTION_LOCK, handle_signal_selected, handle_close_request

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Order Executor Service")

    # Initialize database
    ensure_schema_ready()

    # Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # Subscribe to queues
    await mq_client.subscribe(
        QUEUE_SIGNAL_SELECTED,
        lambda body: handle_signal_selected(body, mq_client),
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

    # Start Smart Position Management background worker (TASK-5.1)
    from order_executor.position_manager import SmartPositionManager
    pos_mgr = SmartPositionManager()

    # Start metrics server (TASK-5.6)
    from shared.metrics import start_service_metrics, ACTIVE_POSITIONS
    start_service_metrics(8012)

    async def position_manager_loop():
        logger.info("Smart Position Manager background worker started (10s interval)")
        while not shutdown_event.is_set():
            try:
                async with EXECUTION_LOCK:
                    events = await asyncio.to_thread(pos_mgr.manage_positions, mq_client)
                if events:
                    logger.info("Smart position manager executed actions", count=len(events), events=events)

                # Update Active Positions gauge
                try:
                    with get_db() as db:
                        count = db.query(ExecutedTrade).filter(ExecutedTrade.status == TradeStatus.OPEN.value).count()
                        ACTIVE_POSITIONS.set(count)
                except Exception:
                    pass
            except Exception as e:
                logger.error("Error in position manager worker loop", error=str(e))

            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                pass

    pos_task = asyncio.create_task(position_manager_loop())

    try:
        logger.info("Service started, waiting for orders")
        await shutdown_event.wait()

    except Exception as e:
        logger.error("Service error", error=str(e))
        raise

    finally:
        pos_task.cancel()
        logger.info("Shutting down...")
        await mq_client.close()
        logger.info("Service stopped")


if __name__ == "__main__":
    asyncio.run(main())
