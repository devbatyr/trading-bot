"""Telegram bot service entry point."""

import asyncio
import signal

from shared.config import get_config
from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import (
    get_rabbitmq_client,
    QUEUE_SIGNAL_CREATED,
    QUEUE_TRADE_EXECUTED,
    QUEUE_SIGNALS_RESOLVED,
    QUEUE_MORNING_BRIEFING,
)

from telegram_bot.bot import TradingTelegramBot
from telegram_bot.consumer import (
    handle_signal_created,
    handle_trade_executed,
    handle_signals_resolved,
    handle_morning_briefing,
)

logger = get_logger(__name__)


async def main():
    """Main entry point."""
    # Setup logging
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info("Starting Telegram Bot Service")

    # Initialize database
    init_db()

    # Start Prometheus metrics server (TASK-5.6)
    from shared.metrics import start_service_metrics
    start_service_metrics(8014)

    # Start Telegram bot
    bot = TradingTelegramBot()
    await bot.start()

    # Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # Subscribe to queues
    await mq_client.subscribe(
        QUEUE_SIGNAL_CREATED,
        lambda body: handle_signal_created(body, bot),
    )
    await mq_client.subscribe(
        QUEUE_TRADE_EXECUTED,
        lambda body: handle_trade_executed(body, bot),
    )
    await mq_client.subscribe(
        QUEUE_SIGNALS_RESOLVED,
        lambda body: handle_signals_resolved(body, bot),
    )
    await mq_client.subscribe(
        QUEUE_MORNING_BRIEFING,
        lambda body: handle_morning_briefing(body, bot),
    )

    # Setup shutdown handlers
    shutdown_event = asyncio.Event()

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("Service started")
        await shutdown_event.wait()

    except Exception as e:
        logger.error("Service error", error=str(e))
        raise

    finally:
        logger.info("Shutting down...")
        await bot.stop()
        await mq_client.close()
        logger.info("Service stopped")


if __name__ == "__main__":
    asyncio.run(main())
