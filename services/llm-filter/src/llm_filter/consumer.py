"""RabbitMQ consumer for processing raw signals through Ollama LLM."""

from typing import Any

from shared.database import get_db
from shared.events import SignalCreatedEvent
from shared.logger import get_logger
from shared.models import TradeSignal
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_CREATED

from llm_filter.enrichment import SentimentEnricher
from llm_filter.models import LLMAnalysisResponse
from llm_filter.ollama_client import OllamaClient

logger = get_logger(__name__)


def calculate_grade(quality_score: int) -> str:
    """Map numeric score (1-10) to signal grade (A/B/C)."""
    if quality_score >= 8:
        return "A"
    elif quality_score >= 5:
        return "B"
    return "C"


async def handle_raw_signal(
    body: dict[str, Any],
    ollama_client: OllamaClient,
    mq_client: RabbitMQClient,
    enricher: SentimentEnricher | None = None,
) -> None:
    """Process incoming raw signal, analyze via Ollama, and publish enriched event."""
    signal_id = body.get("signal_id")
    symbol = body.get("symbol", "UNKNOWN")
    logger.info("Processing raw signal in LLM filter", signal_id=signal_id, symbol=symbol)

    # 0. Enrich with News & Sentiment
    if enricher:
        try:
            body = await enricher.enrich_signal(body)
        except Exception as e:
            logger.warning("Signal enrichment failed", signal_id=signal_id, error=str(e))

    # 1. Analyze with Ollama
    import time
    t0 = time.time()
    analysis: LLMAnalysisResponse | None = await ollama_client.analyze_signal(body)
    req_time = time.time() - t0
    try:
        from shared.metrics import LLM_REQUEST_DURATION_SECONDS, LLM_FALLBACK_COUNT
        LLM_REQUEST_DURATION_SECONDS.observe(req_time)
        if not analysis:
            LLM_FALLBACK_COUNT.labels(reason="offline_or_timeout").inc()
    except Exception:
        pass

    llm_grade: str | None = None
    analysis_dict: dict[str, Any] | None = None
    llm_bypassed = False

    if analysis:
        llm_grade = calculate_grade(analysis.quality_score)
        analysis_dict = analysis.model_dump()
        logger.info(
            "Signal graded by LLM",
            signal_id=signal_id,
            symbol=symbol,
            grade=llm_grade,
            score=analysis.quality_score,
            recommendation=analysis.recommendation,
        )
    else:
        llm_bypassed = True
        analysis_dict = {"status": "bypassed", "reason": "LLM offline or timeout"}
        logger.warning("Signal bypassed LLM filter", signal_id=signal_id, symbol=symbol)

    # 2. Update Database Record
    if signal_id:
        try:
            with get_db() as db:
                db_signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
                if db_signal:
                    db_signal.llm_grade = llm_grade
                    db_signal.llm_analysis = analysis_dict
                    db.commit()
                    logger.info("Updated TradeSignal with LLM audit fields in DB", signal_id=signal_id)
        except Exception as e:
            logger.error("Failed to update TradeSignal with LLM data in DB", signal_id=signal_id, error=str(e))

    # 3. Publish enriched SignalCreatedEvent
    event = SignalCreatedEvent(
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
        trader_approval_prob=body.get("trader_approval_prob"),
        llm_grade=llm_grade,
        llm_analysis=analysis_dict,
        llm_bypassed=llm_bypassed,
    )

    await mq_client.publish(ROUTING_KEY_SIGNAL_CREATED, event)
    logger.info(
        "Published enriched SignalCreatedEvent",
        signal_id=signal_id,
        symbol=symbol,
        grade=llm_grade,
        bypassed=llm_bypassed,
    )
