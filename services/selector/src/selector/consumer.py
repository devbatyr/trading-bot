"""RabbitMQ consumer: signal.scored -> selection -> signal.selected / signal.rejected.

Stub (no model, no ranking): every scored candidate is selected, except
  * news_block=true            -> REJECTED + signal.rejected(rejected_by="news_block")
  * news_bypassed=true         -> selected with size_factor = NEWS_BYPASS_SIZE_FACTOR
(thresholds come from news-filter / config, nothing is tuned here). The real selector
(batching by scan_id, LightGBM ranker, baselines) is ROADMAP phase 3 and must keep this contract:
``select`` decides, ``handle_scored_signal`` persists the audit fields and publishes the event.
"""

from typing import Any

from datetime import datetime

from shared.config import Config, get_config
from shared.database import get_db
from shared.events import SignalRejectedEvent, SignalSelectedEvent
from shared.logger import get_logger
from shared.models import SignalStatus, TradeSignal
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_REJECTED, ROUTING_KEY_SIGNAL_SELECTED

logger = get_logger(__name__)

MODEL_VERSION = "stub"
DECISION_SOURCE = "auto"


def _reject_news_block(signal_id: int, body: dict[str, Any]) -> str:
    """PENDING -> REJECTED with the reason; returns the reason text."""
    p = (body.get("news_features") or {}).get("adverse_event_p")
    reason = f"news_block: p(adverse_event)={p:.2f}" if isinstance(p, (int, float)) else "news_block"
    with get_db() as db:
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
        if signal and signal.status == SignalStatus.PENDING.value:
            signal.status = SignalStatus.REJECTED.value
            signal.rejected_at = datetime.utcnow()
            signal.reject_reason = reason[:100]
            signal.selector_model_version = MODEL_VERSION
            signal.decision_source = DECISION_SOURCE
            db.commit()
    return reason


async def handle_scored_signal(
    body: dict[str, Any],
    mq_client: RabbitMQClient,
    config: Config | None = None,
) -> None:
    """Select the incoming scored signal (stub: always, unless news_block) and publish the decision."""
    config = config or get_config()
    signal_id = body.get("signal_id")
    symbol = body.get("symbol", "UNKNOWN")
    logger.info("Received scored signal", signal_id=signal_id, symbol=symbol)

    if not signal_id:
        logger.error("No signal_id in scored event")
        return

    # collect mode: news features are only being gathered for the cards; they neither block nor resize trades
    collect = config.news_filter_mode != "decide"

    if body.get("news_block") and not collect:
        reason = _reject_news_block(signal_id, body)
        await mq_client.publish(
            ROUTING_KEY_SIGNAL_REJECTED,
            SignalRejectedEvent(signal_id=signal_id, rejected_by="news_block", reject_reason=reason[:100]),
        )
        logger.warning("Signal rejected by news block", signal_id=signal_id, symbol=symbol, reason=reason)
        return

    size_factor = 1.0 if collect or not body.get("news_bypassed") else config.news_bypass_size_factor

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
        size_factor=size_factor,
        decision_source=DECISION_SOURCE,
        news_features=body.get("news_features"),
        news_bypassed=body.get("news_bypassed", False),
    )
    await mq_client.publish(ROUTING_KEY_SIGNAL_SELECTED, event)
    logger.info("Published SignalSelectedEvent", signal_id=signal_id, symbol=symbol, model=MODEL_VERSION, size_factor=size_factor)
