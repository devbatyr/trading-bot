"""Positions router."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional

from shared.models import ExecutedTrade, TradeStatus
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

    class Config:
        from_attributes = True


class ClosePositionRequest(BaseModel):
    reason: Optional[str] = None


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

        try:
            current_price = exchange.get_ticker_price(pos.symbol)
            if pos.direction == "long":
                unrealized_pnl_percent = (
                    (current_price - pos.entry_price) / pos.entry_price * 100 * pos.leverage
                )
            else:
                unrealized_pnl_percent = (
                    (pos.entry_price - current_price) / pos.entry_price * 100 * pos.leverage
                )
            # Approximate unrealized PnL in USDT
            position_value = pos.entry_quantity * pos.entry_price
            unrealized_pnl = position_value * unrealized_pnl_percent / 100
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
        ))

    return result


@router.post("/{trade_id}/close", response_model=ClosePositionResponse)
async def close_position(trade_id: int, request: ClosePositionRequest, db: DBDep):
    """Close a position by ID."""
    trade = db.query(ExecutedTrade).filter(
        ExecutedTrade.id == trade_id,
        ExecutedTrade.status == TradeStatus.OPEN.value
    ).first()

    if not trade:
        raise HTTPException(status_code=404, detail="Open position not found")

    # Close via Binance
    exchange = BinanceFuturesClient()

    try:
        order = exchange.close_position(trade.symbol)

        # Update trade record
        from datetime import datetime
        trade.status = TradeStatus.CLOSED.value
        trade.exit_order_id = str(order.get("orderId", "unknown"))
        trade.exit_price = float(order.get("avgPrice", 0))
        trade.exit_quantity = float(order.get("executedQty", 0))
        trade.closed_at = datetime.utcnow()

        # Calculate PnL
        if trade.direction == "long":
            trade.realized_pnl = (trade.exit_price - trade.entry_price) * trade.entry_quantity
        else:
            trade.realized_pnl = (trade.entry_price - trade.exit_price) * trade.entry_quantity

        trade.realized_pnl_percent = (trade.realized_pnl / (trade.entry_price * trade.entry_quantity)) * 100

        db.commit()

        logger.info("Position closed", trade_id=trade_id, symbol=trade.symbol, pnl=trade.realized_pnl)

        return ClosePositionResponse(
            success=True,
            message=f"Position closed for {trade.symbol}",
            trade_id=trade_id,
            exit_price=trade.exit_price,
            realized_pnl=trade.realized_pnl,
        )

    except Exception as e:
        logger.error("Failed to close position", trade_id=trade_id, error=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to close position: {str(e)}")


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


from sqlalchemy import func