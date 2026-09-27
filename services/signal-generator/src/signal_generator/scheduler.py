"""APScheduler configuration for signal generation."""

import asyncio
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from shared.config import get_config
from shared.events import TriggerResolveEvent, MorningBriefingEvent
from shared.logger import get_logger
from shared.mq import (
    RabbitMQClient,
    get_rabbitmq_client,
    ROUTING_KEY_TRIGGER_RESOLVE,
    ROUTING_KEY_MORNING_BRIEFING,
)

from signal_generator.config import service_config
from signal_generator.scanner import MarketScanner
from signal_generator.session import TradingSessionManager
from signal_generator.briefing import MorningBriefingBuilder

logger = get_logger(__name__)


class SignalScheduler:
    """Manages scheduled scanning jobs with trading session awareness."""

    def __init__(self, mq_client: RabbitMQClient):
        self.mq_client = mq_client
        self.config = get_config()
        self.scheduler = AsyncIOScheduler(timezone=self.config.trading_timezone)
        self.scanner = MarketScanner()
        self.session_manager = TradingSessionManager()

    def setup_jobs(self) -> None:
        """Configure scheduled jobs."""
        # Market scan job (runs every 15 min, checks mode internally)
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

        # Mode transition check at session boundaries (9:00 and 18:00 Almaty)
        self.scheduler.add_job(
            self._mode_transition_job,
            trigger=CronTrigger(
                hour="9,18",
                minute=0,
                timezone=self.config.trading_timezone,
            ),
            id="mode_transition",
            name="Trading Mode Transition",
            replace_existing=True,
        )

        # Weekly dynamic self-calibration and ML preference model retrain (TASK-4.1, TASK-4.3)
        self.scheduler.add_job(
            self._calibration_and_ml_job,
            trigger=CronTrigger(
                day_of_week="sun",
                hour=23,
                minute=0,
                timezone=self.config.trading_timezone,
            ),
            id="calibration_ml_job",
            name="Dynamic Calibration and ML Retrain",
            replace_existing=True,
        )

        logger.info(
            "Scheduler jobs configured",
            scan_interval=service_config.scan_interval_minutes,
            resolve_interval=service_config.resolve_interval_minutes,
            timezone=self.config.trading_timezone,
        )

    async def _scan_job(self) -> None:
        """Run market scan job respecting current trading mode."""
        mode = self.session_manager.get_current_mode()
        logger.info("Running scheduled market scan", mode=mode)

        try:
            if mode == "quiet":
                # Quiet mode: collect data, don't create signals
                count = await self.scanner.scan_and_publish(
                    self.mq_client, quiet=True
                )
                logger.info("Quiet scan complete", snapshots_saved=count)
            else:
                # Active mode: normal signal generation
                count = await self.scanner.scan_and_publish(self.mq_client)
                logger.info("Active scan complete", signals_found=count)
        except Exception as e:
            logger.error("Scheduled scan failed", error=str(e))

    async def scan_now(self) -> int:
        """Run a market scan immediately (triggered via RabbitMQ)."""
        mode = self.session_manager.get_current_mode()
        logger.info("Running manual market scan", mode=mode)
        try:
            if mode == "quiet":
                count = await self.scanner.scan_and_publish(
                    self.mq_client, quiet=True
                )
                logger.info("Manual quiet scan complete", snapshots_saved=count)
                return count
            else:
                count = await self.scanner.scan_and_publish(self.mq_client)
                logger.info("Manual active scan complete", signals_found=count)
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

    async def _mode_transition_job(self) -> None:
        """Check for mode transitions and trigger briefing if switching to active."""
        transition = self.session_manager.check_mode_transition()

        if transition:
            logger.info("Mode transition detected", transition=transition)

            if "quiet->active" in transition:
                # Morning briefing time
                await self._send_morning_briefing()

        # Always update previous mode after check
        current_mode = self.session_manager.get_current_mode()
        self.session_manager.set_previous_mode(current_mode)

    async def _send_morning_briefing(self) -> None:
        """Generate and publish morning briefing."""
        logger.info("Generating morning briefing")
        try:
            builder = MorningBriefingBuilder()
            briefing = builder.build_briefing()

            if briefing:
                await self.mq_client.publish(
                    ROUTING_KEY_MORNING_BRIEFING, briefing
                )
                logger.info("Morning briefing published")
            else:
                logger.warning("No briefing generated (no overnight data)")
        except Exception as e:
            logger.error("Failed to send morning briefing", error=str(e))

    async def _calibration_and_ml_job(self) -> None:
        """Run periodic auto-calibration and ML model update (TASK-4.1, TASK-4.3)."""
        logger.info("Running scheduled auto-calibration and ML update")
        try:
            from signal_generator.ml.preference_model import get_preference_model
            from signal_generator.calibration import get_calibrator

            # 1. Retrain preference model
            pref_model = get_preference_model()
            metrics = pref_model.train()
            logger.info(
                "Preference model retrained",
                samples=metrics.samples_count,
                roc_auc=metrics.roc_auc,
                is_warmup=metrics.is_warmup,
            )

            # 2. Run auto-calibrator within safe corridor
            calibrator = get_calibrator()
            adjustments = calibrator.run_calibration(auto=True)
            logger.info("Auto-calibration cycle finished", adjustments=len(adjustments))
        except Exception as e:
            logger.error("Periodic calibration and ML job failed", error=str(e))

    def start(self) -> None:
        """Start the scheduler."""
        # Initialize previous mode on startup
        current_mode = self.session_manager.get_current_mode()
        self.session_manager.set_previous_mode(current_mode)
        logger.info("Initial trading mode", mode=current_mode)

        self.setup_jobs()
        self.scheduler.start()
        logger.info("Scheduler started")

    async def shutdown(self) -> None:
        """Shutdown the scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        try:
            await self.scanner.close()
        except Exception:
            pass
        logger.info("Scheduler shutdown")
