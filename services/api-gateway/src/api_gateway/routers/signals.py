"""Signals router."""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func
from typing import List, Optional, Literal

from shared.models import (
    TradeSignal,
    SignalStatus,
    MarketContext,
)
from shared.logger import get_logger
from api_gateway.deps import DBDep
from api_gateway.mq import publish_signal_approved, publish_signal_rejected, publish_trigger_scan

router = APIRouter()
logger = get_logger(__name__)


class SignalResponse(BaseModel):
    id: int
    symbol: str
    direction: str
    status: str
    confidence_score: Optional[float]
    entry_price: Optional[float]
    stop_loss: Optional[float]
    take_profit: Optional[float]
    risk_reward_ratio: Optional[float]
    created_at: str

    class Config:
        from_attributes = True


class SignalDetailResponse(SignalResponse):
    technical_analysis: Optional[dict]
    indicators: Optional[dict]
    higher_tf_trend: Optional[str]
    funding_rate: Optional[float]
    market_context: Optional[dict]
    news_sentiment: Optional[dict]


class ScanResponse(BaseModel):
    message: str
    scan_initiated: bool


class ActionResponse(BaseModel):
    success: bool
    message: str
    signal_id: int


@router.get("", response_model=List[SignalResponse])
async def list_signals(
    db: DBDep,
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """List signals with optional filtering."""
    query = db.query(TradeSignal)

    if status:
        query = query.filter(TradeSignal.status == status)

    signals = (
        query.order_by(TradeSignal.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return [
        SignalResponse(
            id=s.id,
            symbol=s.symbol,
            direction=s.direction,
            status=s.status,
            confidence_score=s.confidence_score,
            entry_price=s.entry_price,
            stop_loss=s.stop_loss,
            take_profit=s.take_profit,
            risk_reward_ratio=s.risk_reward_ratio,
            created_at=s.created_at.isoformat() if s.created_at else None,
        )
        for s in signals
    ]


@router.get("/{signal_id}", response_model=SignalDetailResponse)
async def get_signal(signal_id: int, db: DBDep):
    """Get signal details by ID."""
    signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()

    if not signal:
        raise HTTPException(status_code=404, detail="Signal not found")

    market_ctx = None
    if signal.market_context:
        market_ctx = {
            "btc_1h_trend": signal.market_context.btc_1h_trend,
            "btc_4h_trend": signal.market_context.btc_4h_trend,
            "funding_rate": signal.market_context.funding_rate,
            "open_interest": signal.market_context.open_interest,
            "market_structure": signal.market_context.market_structure,
        }

    return SignalDetailResponse(
        id=signal.id,
        symbol=signal.symbol,
        direction=signal.direction,
        status=signal.status,
        confidence_score=signal.confidence_score,
        entry_price=signal.entry_price,
        stop_loss=signal.stop_loss,
        take_profit=signal.take_profit,
        risk_reward_ratio=signal.risk_reward_ratio,
        created_at=signal.created_at.isoformat() if signal.created_at else None,
        technical_analysis=signal.technical_analysis,
        indicators=signal.indicators,
        higher_tf_trend=signal.higher_tf_trend,
        funding_rate=signal.funding_rate,
        market_context=market_ctx,
        news_sentiment=signal.news_sentiment,
    )


@router.post("/scan", response_model=ScanResponse)
async def scan_market():
    """Trigger market scan (handled by signal-generator service via RabbitMQ)."""
    try:
        await publish_trigger_scan(triggered_by="api")
        logger.info("Scan triggered via API")
        return ScanResponse(
            message="Scan triggered - signal-generator will process and notify",
            scan_initiated=True,
        )
    except Exception as e:
        logger.error("Failed to trigger scan", error=str(e))
        return ScanResponse(
            message=f"Failed to trigger scan: {str(e)}",
            scan_initiated=False,
        )


@router.post("/{signal_id}/approve", response_model=ActionResponse)
async def approve_signal(signal_id: int, db: DBDep):
    """Approve a signal and trigger trade execution."""
    signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()

    if not signal:
        raise HTTPException(status_code=404, detail="Signal not found")

    if signal.status != SignalStatus.PENDING.value:
        raise HTTPException(
            status_code=400,
            detail=f"Signal not pending (status: {signal.status})"
        )

    # Update status
    signal.status = SignalStatus.APPROVED.value
    from datetime import datetime
    signal.approved_at = datetime.utcnow()
    db.commit()

    # Publish event to RabbitMQ
    await publish_signal_approved(signal_id)

    logger.info("Signal approved", signal_id=signal_id)

    return ActionResponse(
        success=True,
        message="Signal approved - trade execution queued",
        signal_id=signal_id,
    )


@router.post("/{signal_id}/reject", response_model=ActionResponse)
async def reject_signal(signal_id: int, db: DBDep):
    """Reject a signal."""
    signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()

    if not signal:
        raise HTTPException(status_code=404, detail="Signal not found")

    if signal.status != SignalStatus.PENDING.value:
        raise HTTPException(
            status_code=400,
            detail=f"Signal not pending (status: {signal.status})"
        )

    # Update status
    signal.status = SignalStatus.REJECTED.value
    db.commit()

    # Publish event to RabbitMQ
    await publish_signal_rejected(signal_id)

    logger.info("Signal rejected", signal_id=signal_id)

    return ActionResponse(
        success=True,
        message="Signal rejected",
        signal_id=signal_id,
    )


@router.get("/counts/by-status")
async def get_signal_counts(db: DBDep):
    """Get signal counts grouped by status."""
    counts = (
        db.query(TradeSignal.status, func.count(TradeSignal.id))
        .group_by(TradeSignal.status)
        .all()
    )

    return {status: count for status, count in counts}
