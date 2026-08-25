"""Daemon: APScheduler jobs + Telegram bot polling, runs until interrupted."""

import asyncio
import signal
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler

from binance_bot.analyzer.signal_generator import SignalGenerator
from binance_bot.analyzer.signal_tracker import SignalTracker
from binance_bot.core.config import get_config
from binance_bot.core.database import init_db
from binance_bot.core.exchange_client import BinanceFuturesClient
from binance_bot.core.logger import logger


def run_scan_job() -> None:
    """Scheduled job: scan market, persist signals, notify via Telegram."""
    try:
        generator = SignalGenerator(BinanceFuturesClient())
        signals = generator.scan_market()
        if not signals:
            logger.info("Scheduled scan: no signals found")
            return

        saved = 0
        for sig in signals:
            try:
                if generator.create_database_signal(sig):
                    saved += 1
            except Exception:
                logger.exception("Failed to save signal", symbol=sig.symbol)

        logger.info("Scheduled scan complete", signals_found=len(signals), saved=saved)
    except Exception:
        logger.exception("Scheduled scan job failed")  # daemon keeps running


def run_resolve_job() -> None:
    """Scheduled job: resolve expired signals and record outcomes."""
    try:
        tracker = SignalTracker(BinanceFuturesClient())
        results = tracker.resolve_expired_signals()
        if results:
            logger.info("Scheduled resolve complete", resolved=len(results))

            # Notify about resolved signals summary
            try:
                from binance_bot.telegram_bot import get_telegram_bot
                bot = get_telegram_bot()
                if bot and bot.application:
                    tp = sum(1 for r in results if r["outcome"] == "tp_hit")
                    sl = sum(1 for r in results if r["outcome"] == "sl_hit")
                    neutral = len(results) - tp - sl
                    text = (
                        f"Resolved {len(results)} expired signals\n"
                        f"TP: {tp} | SL: {sl} | Neutral: {neutral}"
                    )
                    bot.send_plain_message_sync(text)
            except Exception as e:
                logger.debug(f"Resolve notification skipped: {e}")
    except Exception:
        logger.exception("Scheduled resolve job failed")


def run_daemon() -> None:
    """Entry point for `python -m binance_bot daemon`."""
    config = get_config()
    init_db()

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_scan_job,
        "interval",
        minutes=config.scan_interval_minutes,
        id="scan",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
        replace_existing=True,
    )
    scheduler.add_job(
        run_resolve_job,
        "interval",
        minutes=config.resolve_interval_minutes,
        id="resolve",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
        replace_existing=True,
    )
    scheduler.start()
    logger.info(
        "Scheduler started",
        scan_interval_minutes=config.scan_interval_minutes,
        resolve_interval_minutes=config.resolve_interval_minutes,
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    bot: Optional[object] = None
    if config.telegram_enabled and config.telegram_bot_token:
        try:
            from binance_bot.telegram_bot import get_telegram_bot

            bot = get_telegram_bot()  # singleton created in main thread
            loop.run_until_complete(bot.start())
            loop.run_until_complete(bot.notify_startup())
        except Exception:
            logger.exception("Telegram bot failed to start; scheduler continues without it")
            bot = None
    else:
        logger.warning("Telegram disabled or token missing; running scheduler only")

    stop_event = asyncio.Event()

    def _request_stop() -> None:
        """Signal handler: request clean shutdown from the event loop."""
        logger.info("Daemon stopping (signal received)")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except (NotImplementedError, RuntimeError):
            # Non-main thread or unsupported platform (e.g. Windows)
            pass

    try:
        loop.run_until_complete(stop_event.wait())
    finally:
        scheduler.shutdown(wait=False)
        if bot:
            loop.run_until_complete(bot.stop())
        loop.close()
        logger.info("Daemon stopped")
