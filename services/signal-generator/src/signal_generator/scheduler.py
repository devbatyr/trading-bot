"""APScheduler configuration for signal generation."""

import asyncio
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from shared.events import TriggerResolveEvent
from shared.logger import get_logger
from shared.mq import RabbitMQClient, get_rabbitmq_client, ROUTING_KEY_TRIGGER_RESOLVE

from signal_generator.config import service_config
from signal_generator.scanner import MarketScanner

logger = get_logger(__name__)


class SignalScheduler:
    """Manages scheduled scanning jobs."""

    def __init__(self, mq_client: RabbitMQClient):
        self.mq_client = mq_client
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.scanner = MarketScanner()

    def setup_jobs(self) -> None:
        """Configure scheduled jobs."""
        # Market scan job
        self.scheduler.add_job(
            self._scan_job,
            trigger=IntervalTrigger(minutes=service_config.scan_interval_minutes),
            id="market_scan",
            name="Market Scan",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

        # Resolution trigger job
        self.scheduler.add_job(
            self._resolve_trigger_job,
            trigger=IntervalTrigger(minutes=service_config.resolve_interval_minutes),
            id="resolve_trigger",
            name="Trigger Signal Resolution",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

        logger.info(
            "Scheduler jobs configured",
            scan_interval=service_config.scan_interval_minutes,
            resolve_interval=service_config.resolve_interval_minutes,
        )

    async def _scan_job(self) -> None:
        """Run market scan job."""
        logger.info("Running scheduled market scan")
        try:
            count = await self.scanner.scan_and_publish(self.mq_client)
            logger.info("Scheduled scan complete", signals_found=count)
        except Exception as e:
            logger.error("Scheduled scan failed", error=str(e))

    async def scan_now(self) -> int:
        """Run a market scan immediately (triggered via RabbitMQ)."""
        logger.info("Running manual market scan")
        try:
            count = await self.scanner.scan_and_publish(self.mq_client)
            logger.info("Manual scan complete", signals_found=count)
            return count
        except Exception as e:
            logger.error("Manual scan failed", error=str(e))
            return 0

    async def _resolve_trigger_job(self) -> None:
        """Trigger signal resolution."""
        logger.info("Triggering signal resolution")
        try:
            event = TriggerResolveEvent(triggered_at=datetime.utcnow())
            await self.mq_client.publish(ROUTING_KEY_TRIGGER_RESOLVE, event)
            logger.info("Resolution trigger sent")
        except Exception as e:
            logger.error("Failed to send resolution trigger", error=str(e))

    def start(self) -> None:
        """Start the scheduler."""
        self.setup_jobs()
        self.scheduler.start()
        logger.info("Scheduler started")

    def shutdown(self) -> None:
        """Shutdown the scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        logger.info("Scheduler shutdown")
