"""RabbitMQ consumer for telegram bot."""

from typing import Any

from shared.logger import get_logger

from telegram_bot.bot import TradingTelegramBot

logger = get_logger(__name__)


async def handle_signal_created(body: dict[str, Any], bot: TradingTelegramBot) -> None:
    """Handle signal created event."""
    logger.info("Received signal created", signal_id=body.get("signal_id"))
    await bot.notify_signal(body)


async def handle_trade_executed(body: dict[str, Any], bot: TradingTelegramBot) -> None:
    """Handle trade executed event."""
    logger.info("Received trade executed", trade_id=body.get("trade_id"))
    await bot.notify_trade_executed(body)


async def handle_signals_resolved(body: dict[str, Any], bot: TradingTelegramBot) -> None:
    """Handle signals resolved event."""
    logger.info("Received signals resolved", count=body.get("resolved_count"))
    await bot.notify_signals_resolved(body)


async def handle_morning_briefing(body: dict[str, Any], bot: TradingTelegramBot) -> None:
    """Handle morning briefing event."""
    logger.info("Received morning briefing")
    await bot.notify_morning_briefing(body)
