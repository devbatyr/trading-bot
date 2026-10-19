"""News-Filter service entry point."""

import asyncio
import signal
from typing import Optional

import redis.asyncio as aioredis
from shared.database import ensure_schema_ready
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_SIGNAL_RAW

from news_filter.config import get_news_filter_config
from news_filter.consumer import handle_raw_signal
from news_filter.enrichment import NewsSources
from news_filter.nimble_client import NimbleClient
from news_filter.regime import RegimeProvider
from news_filter.service import NewsFilterService

logger = get_logger(__name__)


async def main() -> None:
    """Main entry point for news-filter service."""
    config = get_news_filter_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info(
        "Starting News-Filter Service",
        mode=config.news_filter_mode,
        nimble_enabled=config.nimble_enabled,
        nimble_url=config.nimble_url,
        model=config.nimble_model,
        timeout=config.nimble_timeout_seconds,
        block_threshold=config.news_adverse_block_threshold,
    )

    ensure_schema_ready()

    from shared.metrics import start_service_metrics
    start_service_metrics(8015)

    redis_client: Optional[aioredis.Redis] = None
    try:
        redis_client = aioredis.from_url(config.redis_url, decode_responses=True)
        await redis_client.ping()
        logger.info("Connected to Redis")
    except Exception as e:
        logger.warning("Redis unavailable, caching in memory only", error=str(e))
        redis_client = None

    nimble = None
    regime = None
    if config.news_filter_mode == "decide" and config.nimble_enabled:
        nimble = NimbleClient(
            url=config.nimble_url,
            model=config.nimble_model,
            timeout_seconds=config.nimble_timeout_seconds,
            cache_ttl_seconds=config.nimble_cache_ttl_seconds,
            redis_client=redis_client,
        )
        regime = RegimeProvider(nimble, ttl_seconds=config.nimble_cache_ttl_seconds)
    service = NewsFilterService(
        config=config,
        nimble=nimble,
        sources=NewsSources(redis_client=redis_client, config=config),
        regime=regime,
    )

    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    await mq_client.subscribe(
        QUEUE_SIGNAL_RAW,
        lambda body: handle_raw_signal(body, mq_client, service),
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
        if nimble:
            await nimble.close()
        if redis_client:
            await redis_client.aclose()
        logger.info("News-Filter service stopped")


if __name__ == "__main__":
    asyncio.run(main())
