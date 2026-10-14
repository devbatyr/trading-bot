"""RabbitMQ consumer for order executor."""

import asyncio
from datetime import datetime, timezone
from typing import Any

from shared.database import get_db
from shared.events import (
    SignalRejectedEvent,
    TradeExecutedEvent,
    ClosePositionRequest,
    TradeClosedEvent,
)
from shared.logger import get_logger
from shared.models import SignalStatus, TradeSignal
from shared.session_mode import get_current_mode
from shared.mq import (
    RabbitMQClient,
    ROUTING_KEY_SIGNAL_REJECTED,
    ROUTING_KEY_TRADE_EXECUTED,
    ROUTING_KEY_TRADE_CLOSED,
)

from order_executor.executor import OrderExecutor

logger = get_logger(__name__)

# Blocking exchange/DB work runs in a worker thread so the event loop (RabbitMQ heartbeats) stays alive.
# Executions, closes and position management must not interleave (risk checks read shared DB state),
# so they share one lock; this keeps the serialisation the blocking loop used to give implicitly.
EXECUTION_LOCK = asyncio.Lock()


def _accept_selected_signal(signal_id: int, decision_source: str) -> bool:
    """Move a selected signal PENDING -> APPROVED (approved_by="auto") before execution.

    Guards against redelivery and stale signals: only a PENDING, non-expired signal is accepted.
    A signal already APPROVED is accepted only on the manual-override path, where api-gateway
    has done the transition itself.
    """
    with get_db() as db:
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
        if not signal:
            logger.error("Selected signal not found", signal_id=signal_id)
            return False

        if signal.status == SignalStatus.APPROVED.value and decision_source == "manual_override":
            return True

        if signal.status != SignalStatus.PENDING.value:
            logger.warning(
                "Selected signal is not pending, skipping",
                signal_id=signal_id,
                status=signal.status,
            )
            return False

        now = datetime.utcnow()
        # Postgres columns created by migration 001 are timestamptz, the model says naive UTC
        expires_at = signal.expires_at
        if expires_at is not None and expires_at.tzinfo is not None:
            expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
        if expires_at and expires_at <= now:
            logger.warning("Selected signal already expired, skipping", signal_id=signal_id)
            return False

        signal.status = SignalStatus.APPROVED.value
        signal.approved_at = now
        signal.decision_source = signal.decision_source or decision_source
        db.commit()
        logger.info("Signal accepted for execution", signal_id=signal_id, approved_by="auto")
        return True


def _reject_open_signal(signal_id: int, reason: str, from_statuses: tuple[str, ...]) -> bool:
    """Terminal state for a selected signal that did not become a trade: -> REJECTED.

    Frees the symbol for the scanner and keeps the signal out of the "taken" quadrants.
    Only signals currently in ``from_statuses`` are touched (never an executed/finished one).
    """
    with get_db() as db:
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
        if not signal or signal.status not in from_statuses:
            return False
        signal.status = SignalStatus.REJECTED.value
        signal.rejected_at = datetime.utcnow()
        signal.reject_reason = reason[:100]  # column is String(100)
        db.commit()
        return True


async def _reject_and_publish(
    signal_id: int,
    reason: str,
    rejected_by: str,
    mq_client: RabbitMQClient,
    from_statuses: tuple[str, ...] = (SignalStatus.APPROVED.value,),
) -> None:
    if _reject_open_signal(signal_id, reason, from_statuses):
        await mq_client.publish(
            ROUTING_KEY_SIGNAL_REJECTED,
            SignalRejectedEvent(signal_id=signal_id, rejected_by=rejected_by, reject_reason=reason[:100]),
        )
        logger.warning("Signal rejected after selection", signal_id=signal_id, rejected_by=rejected_by, reason=reason)


async def handle_signal_selected(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Handle signal selected event: accept it, run it through the risk manager and execute."""
    logger.info("Received signal selected", signal_id=body.get("signal_id"))

    signal_id = body.get("signal_id")
    try:
        if not signal_id:
            logger.error("No signal_id in event")
            return

        # /pause (QUIET) stops execution too, including the manual override path.
        # Management of already open positions is a separate loop and is not affected.
        if get_current_mode() == "quiet":
            await _reject_and_publish(
                signal_id,
                "paused",
                "pause",
                mq_client,
                from_statuses=(SignalStatus.PENDING.value, SignalStatus.APPROVED.value),
            )
            return

        if not _accept_selected_signal(signal_id, body.get("decision_source") or "auto"):
            return

        executor = OrderExecutor()
        async with EXECUTION_LOCK:
            trade = await asyncio.to_thread(executor.execute_signal, signal_id)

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
        else:
            kind, detail = executor.last_failure or ("execution_error", "unknown")
            reason = detail if kind == "risk_manager" else f"execution_error: {detail}"
            await _reject_and_publish(signal_id, reason, kind, mq_client)

    except Exception as e:
        logger.error("Failed to handle signal selected", error=str(e))
        # Never leave an accepted signal in APPROVED: it blocks the symbol until expiry
        try:
            if signal_id:
                await _reject_and_publish(signal_id, f"execution_error: {e}", "execution_error", mq_client)
        except Exception as inner:
            logger.error("Could not reject failed signal", signal_id=signal_id, error=str(inner))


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
        async with EXECUTION_LOCK:
            result = await asyncio.to_thread(
                executor.close_position,
                trade_id=trade_id,
                close_reason=close_reason,
                closed_by_user_id=closed_by_user_id,
                manually_closed=manually_closed,
            )

        if result:
            # Publish trade closed event
            event = TradeClosedEvent(
                trade_id=trade_id,
                signal_id=result.get("signal_id"),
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
