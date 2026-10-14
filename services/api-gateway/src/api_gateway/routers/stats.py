"""Statistics router."""

import asyncio
from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func
from typing import List, Optional

from shared.models import (
    TradeSignal,
    SignalStatus,
    SignalOutcome,
    SignalOutcomeStatus,
    ExecutedTrade,
    TradeStatus,
    DailyPnL,
)
from shared.logger import get_logger
from api_gateway.deps import DBDep

router = APIRouter()
logger = get_logger(__name__)


class SignalAccuracyStats(BaseModel):
    total_resolved: int
    tp_hit: int
    sl_hit: int
    neutral: int
    tp_hit_pct: float
    sl_hit_pct: float
    neutral_pct: float
    avg_max_profit: float
    avg_max_loss: float


class MissedSignal(BaseModel):
    signal_id: int
    symbol: str
    direction: str
    confidence: float
    max_profit_pct: float


class BacktestRequest(BaseModel):
    symbol: str
    days: int = 30
    timeframe: str = "15m"


class BacktestResponse(BaseModel):
    symbol: str
    days: int
    total_signals: int
    tp_hits: int
    sl_hits: int
    neutrals: int
    win_rate: float
    profit_factor: float


@router.get("/summary")
async def get_stats_summary(db: DBDep):
    """Get overall trading statistics."""
    # Signal counts by status
    signal_counts = (
        db.query(TradeSignal.status, func.count(TradeSignal.id))
        .group_by(TradeSignal.status)
        .all()
    )

    # Outcome statistics
    outcomes = db.query(SignalOutcome).all()
    total_outcomes = len(outcomes)

    if total_outcomes > 0:
        tp_hits = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.TP_HIT.value)
        sl_hits = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.SL_HIT.value)
        neutral = total_outcomes - tp_hits - sl_hits

        tp_hit_pct = (tp_hits / total_outcomes) * 100
        sl_hit_pct = (sl_hits / total_outcomes) * 100
        neutral_pct = (neutral / total_outcomes) * 100

        avg_max_profit = (
            db.query(func.avg(SignalOutcome.max_profit_pct))
            .filter(SignalOutcome.max_profit_pct != None)
            .scalar()
        ) or 0

        avg_max_loss = (
            db.query(func.avg(SignalOutcome.max_loss_pct))
            .filter(SignalOutcome.max_loss_pct != None)
            .scalar()
        ) or 0
    else:
        tp_hits = sl_hits = neutral = 0
        tp_hit_pct = sl_hit_pct = neutral_pct = 0
        avg_max_profit = avg_max_loss = 0

    # Trade statistics
    trades = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
        .all()
    )

    total_pnl = sum(t.realized_pnl or 0 for t in trades)
    winning_trades = sum(1 for t in trades if (t.realized_pnl or 0) > 0)
    win_rate = (winning_trades / len(trades) * 100) if trades else 0

    return {
        "signals": {status: count for status, count in signal_counts},
        "outcomes": {
            "total": total_outcomes,
            "tp_hit": tp_hits,
            "sl_hit": sl_hits,
            "neutral": neutral,
            "tp_hit_pct": round(tp_hit_pct, 1),
            "sl_hit_pct": round(sl_hit_pct, 1),
            "neutral_pct": round(neutral_pct, 1),
        },
        "accuracy": {
            "avg_max_profit": round(avg_max_profit, 2),
            "avg_max_loss": round(avg_max_loss, 2),
        },
        "trades": {
            "total_closed": len(trades),
            "winning": winning_trades,
            "win_rate": round(win_rate, 1),
            "total_pnl": round(total_pnl, 2),
        },
    }


@router.get("/accuracy", response_model=SignalAccuracyStats)
async def get_signal_accuracy(db: DBDep):
    """Get detailed signal accuracy statistics."""
    outcomes = db.query(SignalOutcome).all()
    total = len(outcomes)

    if total == 0:
        return SignalAccuracyStats(
            total_resolved=0,
            tp_hit=0,
            sl_hit=0,
            neutral=0,
            tp_hit_pct=0,
            sl_hit_pct=0,
            neutral_pct=0,
            avg_max_profit=0,
            avg_max_loss=0,
        )

    tp_hit = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.TP_HIT.value)
    sl_hit = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.SL_HIT.value)
    neutral = total - tp_hit - sl_hit

    avg_max_profit = (
        db.query(func.avg(SignalOutcome.max_profit_pct))
        .filter(SignalOutcome.max_profit_pct != None)
        .scalar()
    ) or 0

    avg_max_loss = (
        db.query(func.avg(SignalOutcome.max_loss_pct))
        .filter(SignalOutcome.max_loss_pct != None)
        .scalar()
    ) or 0

    return SignalAccuracyStats(
        total_resolved=total,
        tp_hit=tp_hit,
        sl_hit=sl_hit,
        neutral=neutral,
        tp_hit_pct=round((tp_hit / total) * 100, 1),
        sl_hit_pct=round((sl_hit / total) * 100, 1),
        neutral_pct=round((neutral / total) * 100, 1),
        avg_max_profit=round(avg_max_profit, 2),
        avg_max_loss=round(avg_max_loss, 2),
    )


@router.get("/missed", response_model=List[MissedSignal])
async def get_missed_signals(
    db: DBDep,
    min_profit: float = Query(1.0, description="Minimum profit percentage to consider"),
):
    """Get rejected signals that would have been profitable."""
    # Get rejected signals with outcomes
    rejected_with_outcomes = (
        db.query(TradeSignal, SignalOutcome)
        .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
        .filter(
            TradeSignal.status == SignalStatus.REJECTED.value,
            SignalOutcome.outcome == SignalOutcomeStatus.TP_HIT.value,
            SignalOutcome.max_profit_pct >= min_profit,
        )
        .order_by(SignalOutcome.max_profit_pct.desc())
        .all()
    )

    return [
        MissedSignal(
            signal_id=signal.id,
            symbol=signal.symbol,
            direction=signal.direction,
            confidence=signal.confidence_score or 0,
            max_profit_pct=outcome.max_profit_pct or 0,
        )
        for signal, outcome in rejected_with_outcomes
    ]


@router.post("/backtest")
async def run_backtest(request: BacktestRequest):
    """Run full strategy backtest on historical Binance Futures candles (TASK-5.3)."""
    logger.info("Executing strategy backtest", symbol=request.symbol, days=request.days, timeframe=request.timeframe)
    try:
        from api_gateway.backtest.engine import BacktestEngine
        engine = BacktestEngine()
        result = await asyncio.to_thread(
            engine.run,
            symbol=request.symbol,
            days=request.days,
            timeframe=request.timeframe,
        )
        return {
            "symbol": result.symbol,
            "days": result.days,
            "initial_balance": result.initial_balance,
            "final_balance": result.final_balance,
            "total_net_pnl_usd": result.total_net_pnl_usd,
            "total_return_pct": result.total_return_pct,
            "total_trades": result.total_trades,
            "winning_trades": result.winning_trades,
            "losing_trades": result.losing_trades,
            "win_rate_pct": result.win_rate_pct,
            "profit_factor": result.profit_factor,
            "max_drawdown_pct": result.max_drawdown_pct,
            "sharpe_ratio": result.sharpe_ratio,
            "total_fees_paid": result.total_fees_paid,
            "equity_curve": result.equity_curve,
            "trades": result.trades,
        }
    except Exception as e:
        logger.error("Backtest execution failed", error=str(e))
        return {
            "error": str(e),
            "symbol": request.symbol,
            "days": request.days,
            "total_trades": 0,
        }


@router.get("/performance/daily")
async def get_daily_performance(db: DBDep, days: int = Query(30, ge=1, le=365)):
    """Get daily P&L performance."""
    from datetime import datetime, timedelta

    start_date = datetime.utcnow() - timedelta(days=days)

    daily_pnl = (
        db.query(DailyPnL)
        .filter(DailyPnL.date >= start_date)
        .order_by(DailyPnL.date.desc())
        .all()
    )

    return [
        {
            "date": p.date.strftime("%Y-%m-%d"),
            "net_pnl": round(p.net_pnl, 2),
            "total_trades": p.total_trades,
            "win_rate": round(p.win_rate, 1) if p.win_rate else None,
        }
        for p in daily_pnl
    ]