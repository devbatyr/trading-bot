"""Position tracking and management."""

from dataclasses import dataclass
from typing import Dict, List, Optional

from binance_bot.core.config import get_config
from binance_bot.core.database import get_db, ExecutedTrade, TradeStatus


@dataclass
class Position:
    """Position data."""
    symbol: str
    direction: str
    entry_price: float
    entry_quantity: float
    current_price: float
    stop_loss: float
    take_profit: float
    leverage: int
    unrealized_pnl: float
    unrealized_pnl_percent: float


class PositionManager:
    """Manages open positions."""

    def __init__(self, exchange_client):
        self.exchange = exchange_client

    def get_positions(self) -> List[Position]:
        """Get all open positions with current P&L."""
        with get_db() as db:
            trades = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN)
                .all()
            )

        positions = []
        for trade in trades:
            try:
                current_price = self.exchange.get_ticker_price(trade.symbol)
            except:
                current_price = trade.entry_price

            # Calculate P&L
            if trade.direction == "long":
                pnl = (current_price - trade.entry_price) * trade.entry_quantity * trade.leverage
                pnl_pct = ((current_price - trade.entry_price) / trade.entry_price) * 100 * trade.leverage
            else:
                pnl = (trade.entry_price - current_price) * trade.entry_quantity * trade.leverage
                pnl_pct = ((trade.entry_price - current_price) / trade.entry_price) * 100 * trade.leverage

            positions.append(
                Position(
                    symbol=trade.symbol,
                    direction=trade.direction,
                    entry_price=trade.entry_price,
                    entry_quantity=trade.entry_quantity,
                    current_price=current_price,
                    stop_loss=trade.stop_loss_price,
                    take_profit=trade.take_profit_price,
                    leverage=trade.leverage,
                    unrealized_pnl=pnl,
                    unrealized_pnl_percent=pnl_pct,
                )
            )

        return positions

    def get_position(self, symbol: str) -> Optional[Position]:
        """Get position for a specific symbol."""
        positions = self.get_positions()
        for pos in positions:
            if pos.symbol == symbol:
                return pos
        return None

    def update_paper_balance(self, pnl: float):
        """Update paper balance with P&L."""
        config = get_config()
        if config.dry_run:
            # In a real implementation, this would update a file or DB
            # For now, just log it
            import structlog
            logger = structlog.get_logger()
            logger.info("Paper balance update", pnl=pnl, new_balance=config.paper_balance + pnl)
