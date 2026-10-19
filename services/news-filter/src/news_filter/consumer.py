"""RabbitMQ consumer: signal.raw -> news features (Nimble) -> signal.scored.

Nimble unavailable / unusable answer -> news_features={"status": "unavailable"}, news_bypassed=true; the pipeline
never waits on it for more than the client timeout (and a circuit breaker skips it while it is down).
"""

import time
from typing import Any

from shared.database import get_db
from shared.events import SignalScoredEvent
from shared.logger import get_logger
from shared.models import TradeSignal
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_SCORED

from news_filter.service import NewsFilterService

logger = get_logger(__name__)


async def handle_raw_signal(body: dict[str, Any], mq_client: RabbitMQClient, service: NewsFilterService) -> None:
    """Process incoming raw signal and publish SignalScoredEvent."""
    signal_id = body.get("signal_id")
    symbol = body.get("symbol", "UNKNOWN")
    logger.info("Processing raw signal in news filter", signal_id=signal_id, symbol=symbol)

    t0 = time.time()
    result = await service.process(body)
    news_features, news_bypassed, news_block = result.news_features, result.news_bypassed, result.news_block

    if signal_id:
        try:
            with get_db() as db:
                db_signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
                if db_signal:
                    db_signal.news_features = news_features
                    db_signal.news_snapshot = result.news_snapshot
                    if result.card_text is not None:
                        db_signal.card_text = result.card_text
                        db_signal.card_schema_version = result.card_schema_version
                    db.commit()
        except Exception as e:
            logger.error("Failed to store news_features", signal_id=signal_id, error=str(e))

    event = SignalScoredEvent(
        signal_id=signal_id,
        symbol=body["symbol"],
        direction=body["direction"],
        confidence=body["confidence"],
        entry_price=body["entry_price"],
        stop_loss=body["stop_loss"],
        take_profit=body["take_profit"],
        risk_reward_ratio=body["risk_reward_ratio"],
        higher_tf_trend=body.get("higher_tf_trend"),
        funding_rate=body.get("funding_rate"),
        technical_score=body.get("technical_score"),
        market_structure=body.get("market_structure"),
        indicators=body.get("indicators"),
        confluences=body.get("confluences"),
        news_features=news_features,
        news_bypassed=news_bypassed,
        news_block=news_block,
        card_schema_version=result.card_schema_version,
        scan_id=body.get("scan_id"),
        signal_ts=body.get("signal_ts"),
    )
    await mq_client.publish(ROUTING_KEY_SIGNAL_SCORED, event)

    try:
        from shared.metrics import (
            NEWS_ADVERSE_EVENT_PROBABILITY,
            NEWS_BLOCK_TOTAL,
            NEWS_BYPASSED_TOTAL,
            NEWS_FILTER_DURATION_SECONDS,
            NEWS_PROCESSED_TOTAL,
        )

        NEWS_FILTER_DURATION_SECONDS.observe(time.time() - t0)
        NEWS_PROCESSED_TOTAL.labels(status=news_features.get("status", "unavailable")).inc()
        if news_features.get("status") == "collect":
            pass  # Nimble is not consulted in collect mode: no bypass, no probability
        elif news_bypassed:
            NEWS_BYPASSED_TOTAL.labels(reason="nimble_unavailable").inc()
        else:
            NEWS_ADVERSE_EVENT_PROBABILITY.observe(news_features["adverse_event_p"])
        if news_block:
            NEWS_BLOCK_TOTAL.inc()
    except Exception:
        pass

    logger.info(
        "Published SignalScoredEvent",
        signal_id=signal_id,
        symbol=symbol,
        status=news_features.get("status"),
        news_bypassed=news_bypassed,
        news_block=news_block,
        adverse_event_p=news_features.get("adverse_event_p"),
    )
