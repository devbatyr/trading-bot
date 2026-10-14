"""RabbitMQ consumer: signal.raw -> news features -> signal.scored.

Phase 0: pass-through. No news model is connected yet (Nimble arrives in ROADMAP phase 1), so every
candidate is published with ``news_features={"status": "unavailable"}`` and ``news_bypassed=True``.
"""

import time
from typing import Any

from shared.database import get_db
from shared.events import SignalScoredEvent
from shared.logger import get_logger
from shared.models import TradeSignal
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_SCORED

logger = get_logger(__name__)

NEWS_UNAVAILABLE: dict[str, Any] = {"status": "unavailable"}


async def handle_raw_signal(body: dict[str, Any], mq_client: RabbitMQClient) -> None:
    """Process incoming raw signal and publish SignalScoredEvent."""
    signal_id = body.get("signal_id")
    symbol = body.get("symbol", "UNKNOWN")
    logger.info("Processing raw signal in news filter", signal_id=signal_id, symbol=symbol)

    t0 = time.time()
    news_features = dict(NEWS_UNAVAILABLE)
    news_bypassed = True

    # Persist features on the signal row
    if signal_id:
        try:
            with get_db() as db:
                db_signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
                if db_signal:
                    db_signal.news_features = news_features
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
        scan_id=body.get("scan_id"),
    )
    await mq_client.publish(ROUTING_KEY_SIGNAL_SCORED, event)

    try:
        from shared.metrics import NEWS_FILTER_DURATION_SECONDS, NEWS_BYPASSED_TOTAL
        NEWS_FILTER_DURATION_SECONDS.observe(time.time() - t0)
        if news_bypassed:
            NEWS_BYPASSED_TOTAL.labels(reason="no_news_model").inc()
    except Exception:
        pass

    logger.info(
        "Published SignalScoredEvent",
        signal_id=signal_id,
        symbol=symbol,
        news_bypassed=news_bypassed,
    )
