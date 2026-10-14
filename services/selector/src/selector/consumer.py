"""RabbitMQ consumer: signal.scored -> selection -> signal.selected.

Phase 0 stub: no model, no ranking. Every scored candidate is selected as is. The real selector
(batching by scan_id, LightGBM ranker, baselines) is ROADMAP phase 3 and must keep this contract:
``select`` decides, ``handle_scored_signal`` persists the audit fields and publishes the event.
"""

from typing import Any

from shared.database import get_db
from shared.events import SignalSelectedEvent
from shared.logger import get_logger
from shared.models import TradeSignal
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_SELECTED

logger = get_logger(__name__)

MODEL_VERSION = "stub"
DECISION_SOURCE = "auto"


async def handle_scored_signal(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Select the incoming scored signal (stub: always) and publish SignalSelectedEvent."""
    signal_id = body.get("signal_id")
    symbol = body.get("symbol", "UNKNOWN")
    logger.info("Received scored signal", signal_id=signal_id, symbol=symbol)

    if not signal_id:
        logger.error("No signal_id in scored event")
        return

    try:
        with get_db() as db:
            db_signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
            if db_signal:
                db_signal.selector_score = None
                db_signal.selector_rank = None
                db_signal.selector_model_version = MODEL_VERSION
                db_signal.decision_source = DECISION_SOURCE
                db.commit()
    except Exception as e:
        logger.error("Failed to store selector audit fields", signal_id=signal_id, error=str(e))

    event = SignalSelectedEvent(
        signal_id=signal_id,
        symbol=symbol,
        direction=body["direction"],
        scan_id=body.get("scan_id"),
        selector_score=None,
        selector_rank=None,
        selector_model_version=MODEL_VERSION,
        size_factor=1.0,
        decision_source=DECISION_SOURCE,
        news_features=body.get("news_features"),
        news_bypassed=body.get("news_bypassed", False),
    )
    await mq_client.publish(ROUTING_KEY_SIGNAL_SELECTED, event)
    logger.info("Published SignalSelectedEvent", signal_id=signal_id, symbol=symbol, model=MODEL_VERSION)
