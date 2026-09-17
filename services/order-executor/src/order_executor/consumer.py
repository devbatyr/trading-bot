"""RabbitMQ consumer for order executor."""

from typing import Any

from shared.events import (
    SignalApprovedEvent,
    TradeExecutedEvent,
    ClosePositionRequest,
    TradeClosedEvent,
)
from shared.logger import get_logger
from shared.mq import RabbitMQClient, ROUTING_KEY_TRADE_EXECUTED, ROUTING_KEY_TRADE_CLOSED

from order_executor.executor import OrderExecutor

logger = get_logger(__name__)


async def handle_signal_approved(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Handle signal approved event."""
    logger.info("Received signal approved", signal_id=body.get("signal_id"))

    try:
        signal_id = body.get("signal_id")
        if not signal_id:
            logger.error("No signal_id in event")
            return

        executor = OrderExecutor()
        trade = executor.execute_signal(signal_id)

        if trade:
            # Publish trade executed event
            event = TradeExecutedEvent(
                trade_id=trade.id,
                signal_id=signal_id,
                symbol=trade.symbol,
                direction=trade.direction,
                entry_price=trade.entry_price,
                entry_quantity=trade.entry_quantity,
                leverage=trade.leverage,
                stop_loss_price=trade.stop_loss_price,
                take_profit_price=trade.take_profit_price,
            )

            await mq_client.publish(ROUTING_KEY_TRADE_EXECUTED, event)
            logger.info("Trade executed event published", trade_id=trade.id)

    except Exception as e:
        logger.error("Failed to handle signal approved", error=str(e))


async def handle_close_request(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Handle close position request."""
    logger.info("Received close request", trade_id=body.get("trade_id"))

    try:
        trade_id = body.get("trade_id")
        if not trade_id:
            logger.error("No trade_id in event")
            return

        close_reason = body.get("reason")
        closed_by_user_id = body.get("telegram_user_id")
        manually_closed = body.get("manually_closed", True)

        executor = OrderExecutor()
        result = executor.close_position(
            trade_id=trade_id,
            close_reason=close_reason,
            closed_by_user_id=closed_by_user_id,
            manually_closed=manually_closed,
        )

        if result:
            # Publish trade closed event
            event = TradeClosedEvent(
                trade_id=trade_id,
                signal_id=result.get("signal_id") or 0,
                symbol=result.get("symbol", "unknown"),
                exit_price=result["exit_price"],
                realized_pnl=result["realized_pnl"],
                realized_pnl_percent=result["realized_pnl_percent"],
                close_reason=close_reason,
                manually_closed=manually_closed,
                closed_by_user_id=closed_by_user_id,
            )

            await mq_client.publish(ROUTING_KEY_TRADE_CLOSED, event)
            logger.info("Trade closed event published", trade_id=trade_id, reason=close_reason)

    except Exception as e:
        logger.error("Failed to handle close request", error=str(e))
