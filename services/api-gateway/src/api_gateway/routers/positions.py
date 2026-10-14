"""Positions router."""

import asyncio
from datetime import datetime
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from typing import List, Optional

from shared.models import ExecutedTrade, TradeStatus, TraderAction
from shared.binance_client import BinanceFuturesClient
from shared.logger import get_logger
from api_gateway.deps import DBDep

router = APIRouter()
logger = get_logger(__name__)


class PositionResponse(BaseModel):
    id: int
    symbol: str
    direction: str
    status: str
    entry_price: Optional[float]
    current_price: Optional[float]
    entry_quantity: Optional[float]
    leverage: int
    unrealized_pnl: Optional[float]
    unrealized_pnl_percent: Optional[float]
    stop_loss_price: Optional[float]
    take_profit_price: Optional[float]
    opened_at: str
    # Money put into the order (USDT)
    notional: Optional[float] = None      # entry_price * entry_quantity
    margin: Optional[float] = None        # notional / leverage

    class Config:
        from_attributes = True


class ClosePositionRequest(BaseModel):
    reason: Optional[str] = None
    telegram_user_id: Optional[int] = None
    telegram_username: Optional[str] = None


class ClosePositionResponse(BaseModel):
    success: bool
    message: str
    trade_id: int
    exit_price: Optional[float]
    realized_pnl: Optional[float]


class TradeHistoryResponse(BaseModel):
    id: int
    symbol: str
    direction: str
    entry_price: Optional[float]
    exit_price: Optional[float]
    realized_pnl: Optional[float]
    realized_pnl_percent: Optional[float]
    closed_at: Optional[str]

    class Config:
        from_attributes = True


@router.get("/open", response_model=List[PositionResponse])
async def list_open_positions(db: DBDep):
    """List all open positions with current P&L."""
    positions = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
        .order_by(ExecutedTrade.opened_at.desc())
        .all()
    )

    # Get current prices
    exchange = BinanceFuturesClient()
    result = []

    for pos in positions:
        current_price = None
        unrealized_pnl = None
        unrealized_pnl_percent = None
        notional = (pos.entry_quantity or 0) * (pos.entry_price or 0)
        margin = notional / pos.leverage if pos.leverage else notional

        try:
            current_price = await asyncio.to_thread(exchange.get_ticker_price, pos.symbol)
            if pos.direction == "long":
                unrealized_pnl_percent = (
                    (current_price - pos.entry_price) / pos.entry_price * 100 * pos.leverage
                )
            else:
                unrealized_pnl_percent = (
                    (pos.entry_price - current_price) / pos.entry_price * 100 * pos.leverage
                )
            # Approximate unrealized PnL in USDT
            unrealized_pnl = notional * unrealized_pnl_percent / 100
        except Exception as e:
            logger.warning("Failed to get current price", symbol=pos.symbol, error=str(e))

        result.append(PositionResponse(
            id=pos.id,
            symbol=pos.symbol,
            direction=pos.direction,
            status=pos.status,
            entry_price=pos.entry_price,
            current_price=current_price,
            entry_quantity=pos.entry_quantity,
            leverage=pos.leverage,
            unrealized_pnl=unrealized_pnl,
            unrealized_pnl_percent=unrealized_pnl_percent,
            stop_loss_price=pos.stop_loss_price,
            take_profit_price=pos.take_profit_price,
            opened_at=pos.opened_at.isoformat() if pos.opened_at else None,
            notional=round(notional, 2),
            margin=round(margin, 2),
        ))

    return result


@router.post("/{trade_id}/close", response_model=ClosePositionResponse)
async def close_position(trade_id: int, db: DBDep, request: Optional[ClosePositionRequest] = None):
    """Request closing a position by ID (executed by order-executor via RabbitMQ)."""
    trade = db.query(ExecutedTrade).filter(
        ExecutedTrade.id == trade_id,
        ExecutedTrade.status == TradeStatus.OPEN.value
    ).first()

    if not trade:
        raise HTTPException(status_code=404, detail="Open position not found")

    close_reason = request.reason if request else None
    user_id = request.telegram_user_id if request else None
    username = request.telegram_username if request else None

    # Calculate current price and unrealized PnL snapshot
    client = BinanceFuturesClient()
    current_price = None
    unrealized_pnl = None
    try:
        current_price = await asyncio.to_thread(client.get_ticker_price, trade.symbol)
        qty = float(trade.entry_quantity or 0.0)
        if trade.direction == "long":
            unrealized_pnl = (current_price - trade.entry_price) * qty
        else:
            unrealized_pnl = (trade.entry_price - current_price) * qty
    except Exception:
        pass

    try:
        # Record TraderAction audit
        action = TraderAction(
            signal_id=trade.signal_id,
            trade_id=trade.id,
            telegram_user_id=user_id,
            telegram_username=username,
            action_type="position_closed_manual",
            close_reason=close_reason,
            market_snapshot={
                "symbol": trade.symbol,
                "direction": trade.direction,
                "entry_price": trade.entry_price,
                "current_price": current_price,
            },
            pnl_at_action=unrealized_pnl,
            created_at=datetime.utcnow(),
        )
        db.add(action)
        db.commit()

        from api_gateway.mq import publish_close_request
        await publish_close_request(
            trade_id=trade_id,
            requested_by="telegram" if user_id else "api",
            reason=close_reason,
            telegram_user_id=user_id,
            telegram_username=username,
        )

        logger.info("Close request published with audit", trade_id=trade_id, symbol=trade.symbol, reason=close_reason, user_id=user_id)

        return ClosePositionResponse(
            success=True,
            message=f"Close requested for {trade.symbol} - order-executor will process",
            trade_id=trade_id,
            exit_price=None,
            realized_pnl=None,
        )

    except Exception as e:
        logger.error("Failed to publish close request", trade_id=trade_id, error=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to request close: {str(e)}")


@router.get("/history", response_model=List[TradeHistoryResponse])
async def get_trade_history(
    db: DBDep,
    limit: int = 100,
    offset: int = 0,
):
    """Get closed trade history."""
    trades = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
        .order_by(ExecutedTrade.closed_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return [
        TradeHistoryResponse(
            id=t.id,
            symbol=t.symbol,
            direction=t.direction,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            realized_pnl=t.realized_pnl,
            realized_pnl_percent=t.realized_pnl_percent,
            closed_at=t.closed_at.isoformat() if t.closed_at else None,
        )
        for t in trades
    ]


@router.get("/summary")
async def get_positions_summary(db: DBDep):
    """Get summary of all positions."""
    open_count = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
        .count()
    )

    closed_count = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
        .count()
    )

    total_pnl = (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
        .with_entities(func.sum(ExecutedTrade.realized_pnl))
        .scalar()
    ) or 0

    return {
        "open_positions": open_count,
        "closed_trades": closed_count,
        "total_realized_pnl": round(total_pnl, 2),
    }