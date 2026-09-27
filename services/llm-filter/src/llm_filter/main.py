"""LLM-Filter service entry point."""

import asyncio
import signal
from typing import Optional

import redis.asyncio as aioredis
from shared.database import init_db
from shared.logger import get_logger, setup_logging
from shared.mq import get_rabbitmq_client, QUEUE_SIGNAL_RAW

from llm_filter.config import get_llm_filter_config
from llm_filter.consumer import handle_raw_signal
from llm_filter.ollama_client import OllamaClient

logger = get_logger(__name__)


async def run_health_check_loop(ollama_client: OllamaClient, stop_event: asyncio.Event) -> None:
    """Periodically check Ollama status and update Redis."""
    while not stop_event.is_set():
        try:
            is_healthy = await ollama_client.health_check()
            logger.debug("Ollama periodic health check", healthy=is_healthy)
        except Exception as e:
            logger.warning("Periodic health check exception", error=str(e))
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
        except asyncio.TimeoutError:
            pass


async def main() -> None:
    """Main entry point for llm-filter service."""
    config = get_llm_filter_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    logger.info(
        "Starting LLM-Filter Service",
        ollama_url=config.ollama_url,
        model=config.llm_model,
        timeout=config.llm_timeout_seconds,
    )

    # 1. Initialize DB
    init_db()
    logger.info("Database initialized")

    # Start Prometheus metrics server (TASK-5.6)
    from shared.metrics import start_service_metrics
    start_service_metrics(8015)

    # 2. Initialize Redis client
    redis_client: Optional[aioredis.Redis] = None
    try:
        redis_client = aioredis.from_url(config.redis_url, decode_responses=True)
        await redis_client.ping()
        logger.info("Connected to Redis")
    except Exception as e:
        logger.warning("Could not connect to Redis for LLM cache", error=str(e))

    # 3. Initialize Ollama Client & Sentiment Enricher
    from llm_filter.enrichment import SentimentEnricher
    enricher = SentimentEnricher(redis_client=redis_client)
    ollama_client = OllamaClient(config, redis_client=redis_client)
    initial_health = await ollama_client.health_check()
    logger.info("Initial Ollama health check", healthy=initial_health, url=config.ollama_url)

    # 4. Connect to RabbitMQ
    mq_client = await get_rabbitmq_client()
    logger.info("Connected to RabbitMQ")

    # 5. Subscribe to raw signals queue
    await mq_client.subscribe(
        QUEUE_SIGNAL_RAW,
        lambda body: handle_raw_signal(body, ollama_client, mq_client, enricher=enricher),
    )
    logger.info("Subscribed to raw signals queue", queue=QUEUE_SIGNAL_RAW)

    # 6. Setup shutdown and background health check
    shutdown_event = asyncio.Event()
    health_task = asyncio.create_task(run_health_check_loop(ollama_client, shutdown_event))

    def signal_handler(sig, frame):
        logger.info("Shutdown signal received")
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        logger.info("LLM-Filter service ready, listening for signals")
        await shutdown_event.wait()
    finally:
        logger.info("Shutting down LLM-Filter service...")
        shutdown_event.set()
        health_task.cancel()
        try:
            await health_task
        except asyncio.CancelledError:
            pass

        await mq_client.close()
        if redis_client:
            await redis_client.aclose()
        logger.info("LLM-Filter service stopped")


if __name__ == "__main__":
    asyncio.run(main())
