"""Order management and execution."""

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Union

from binance_bot.core.database import (
    ExecutedTrade,
    SignalStatus,
    TradeStatus,
    get_db,
)


# Trade/Side/Type enums for order manager
class TradeSide:
    """Trade side constants."""
    BUY = "BUY"
    SELL = "SELL"


class TradeType:
    """Trade type constants."""
    MARKET = "market"
    LIMIT = "limit"
from binance_bot.core.logger import logger


class OrderStatus(Enum):
    """Order execution status."""
    PENDING = "pending"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    ERROR = "error"


@dataclass
class OrderResult:
    """Result of order execution."""
    success: bool
    order_id: Optional[str] = None
    status: str = ""
    filled_qty: float = 0.0
    avg_price: float = 0.0
    error: Optional[str] = None


@dataclass
class TradeSetup:
    """Trade setup parameters."""
    symbol: str
    side: str  # "BUY" or "SELL"
    order_type: str  # "MARKET", "LIMIT"
    quantity: float
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    leverage: int = 1


class OrderManager:
    """Manages order execution for Binance Futures."""

    def __init__(self, exchange_client):
        """Initialize with exchange client."""
        self.exchange = exchange_client
        self.positions: Dict[str, Dict] = {}  # symbol -> position info

    def calculate_position_size(
        self,
        symbol: str,
        entry_price: float,
        stop_loss: float,
        risk_percent: float,
        account_balance: float,
    ) -> float:
        """Calculate position size based on risk parameters."""
        # Risk amount in USDT
        risk_amount = account_balance * risk_percent

        # Risk per unit
        risk_per_unit = abs(entry_price - stop_loss)

        if risk_per_unit == 0:
            logger.warning("Stop loss equals entry price, using default 1%")
            risk_per_unit = entry_price * 0.01

        # Position size in base asset (BTC, ETH, etc.)
        position_size = risk_amount / risk_per_unit

        logger.info(
            "Position sizing calculated",
            symbol=symbol,
            risk_amount=risk_amount,
            position_size=position_size,
            entry_price=entry_price,
            stop_loss=stop_loss,
        )

        return position_size

    def execute_entry_order(self, setup: TradeSetup) -> OrderResult:
        """Execute entry order."""
        from binance_bot.core.config import get_config

        config = get_config()

        # DRY RUN: Simulate execution
        if config.dry_run:
            logger.info(
                "DRY RUN: Simulated entry order",
                symbol=setup.symbol,
                side=setup.side,
                quantity=setup.quantity,
                entry_price=setup.entry_price,
            )
            return OrderResult(
                success=True,
                order_id=f"DRY_{setup.symbol}_{int(__import__('time').time())}",
                status="FILLED",
                filled_qty=setup.quantity,
                avg_price=setup.entry_price or 79000.0,
            )

        # LIVE: Execute real order
        try:
            result = self.exchange.create_order(
                symbol=setup.symbol,
                side=setup.side,
                order_type=setup.order_type,
                quantity=setup.quantity,
                price=setup.entry_price if setup.order_type == "LIMIT" else None,
            )

            return OrderResult(
                success=True,
                order_id=str(result.get("orderId", "")),
                status="FILLED",
                filled_qty=float(result.get("executedQty", 0)),
                avg_price=float(result.get("avgPrice", setup.entry_price or 0)),
            )

        except Exception as e:
            logger.error(f"Order execution failed: {e}")
            return OrderResult(success=False, error=str(e))

    def place_stop_loss_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
    ) -> OrderResult:
        """Place stop loss order."""
        from binance_bot.core.config import get_config

        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Simulated stop loss order",
                symbol=symbol,
                side=side,
                stop_price=stop_price,
            )
            return OrderResult(
                success=True,
                order_id=f"DRY_SL_{symbol}_{int(__import__('time').time())}",
                status="OPEN",
            )

        try:
            # For Binance Futures, this would be a STOP_MARKET order
            result = self.exchange.create_order(
                symbol=symbol,
                side=side,  # Opposite side for SL
                order_type="STOP_MARKET",
                quantity=quantity,
                stop_price=stop_price,
            )
            return OrderResult(
                success=True,
                order_id=str(result.get("orderId", "")),
                status="OPEN",
            )
        except Exception as e:
            logger.error(f"Stop loss order failed: {e}")
            return OrderResult(success=False, error=str(e))

    def place_take_profit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        take_profit_price: float,
    ) -> OrderResult:
        """Place take profit order."""
        from binance_bot.core.config import get_config

        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Simulated take profit order",
                symbol=symbol,
                side=side,
                take_profit=take_profit_price,
            )
            return OrderResult(
                success=True,
                order_id=f"DRY_TP_{symbol}_{int(__import__('time').time())}",
                status="OPEN",
            )

        try:
            result = self.exchange.create_order(
                symbol=symbol,
                side=side,
                order_type="TAKE_PROFIT_MARKET",
                quantity=quantity,
                stop_price=take_profit_price,
            )
            return OrderResult(
                success=True,
                order_id=str(result.get("orderId", "")),
                status="OPEN",
            )
        except Exception as e:
            logger.error(f"Take profit order failed: {e}")
            return OrderResult(success=False, error=str(e))

    def close_position(self, symbol: str, quantity: float, side: str) -> OrderResult:
        """Close an open position."""
        from binance_bot.core.config import get_config

        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Simulated position close",
                symbol=symbol,
                quantity=quantity,
                side=side,
            )
            # Simulate current price
            current_price = 80000.0  # Would fetch from exchange
            return OrderResult(
                success=True,
                order_id=f"DRY_CLOSE_{symbol}",
                status="FILLED",
                filled_qty=quantity,
                avg_price=current_price,
            )

        try:
            result = self.exchange.create_order(
                symbol=symbol,
                side=side,  # Opposite side to close
                order_type="MARKET",
                quantity=quantity,
            )
            return OrderResult(
                success=True,
                order_id=str(result.get("orderId", "")),
                status="FILLED",
                filled_qty=float(result.get("executedQty", 0)),
                avg_price=float(result.get("avgPrice", 0)),
            )
        except Exception as e:
            logger.error(f"Close position failed: {e}")
            return OrderResult(success=False, error=str(e))


def approve_signal_and_trade(
    signal_id: int,
    order_manager: OrderManager,
) -> Dict:
    """Approve a signal and execute the trade.

    This is the main function called from UI when user clicks 'Approve'.
    """
    from binance_bot.core.config import get_config

    config = get_config()

    with get_db() as db:
        signal = db.query(ExecutedTrade.__table__.metadata.tables["trade_signals"]).filter(
            ExecutedTrade.__table__.metadata.tables["trade_signals"].c.id == signal_id
        ).first()

        if not signal:
            return {"success": False, "error": "Signal not found"}

        # Update signal status
        db.execute(
            ExecutedTrade.__table__.metadata.tables["trade_signals"].update()
            .where(ExecutedTrade.__table__.metadata.tables["trade_signals"].c.id == signal_id)
            .values({"status": SignalStatus.APPROVED})
        )
        db.commit()

        # Get account balance for position sizing
        if config.dry_run:
            balance = config.paper_balance
        else:
            try:
                balance_data = order_manager.exchange.get_account_balance("USDT")
                balance = balance_data["available_balance"]
            except:
                balance = config.paper_balance

        # Calculate position size
        position_size = order_manager.calculate_position_size(
            symbol=signal.symbol,
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            risk_percent=config.risk_per_trade,
            account_balance=balance,
        )

        # Determine sides
        if signal.direction == "long":
            entry_side = "BUY"
            exit_side = "SELL"
        else:
            entry_side = "SELL"
            exit_side = "BUY"

        # Execute entry order
        setup = TradeSetup(
            symbol=signal.symbol,
            side=entry_side,
            order_type="MARKET",  # Use market for immediate fill
            quantity=position_size,
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            leverage=config.leverage,
        )

        entry_result = order_manager.execute_entry_order(setup)

        if not entry_result.success:
            # Revert signal status
            db.execute(
                ExecutedTrade.__table__.metadata.tables["trade_signals"].update()
                .where(ExecutedTrade.__table__.metadata.tables["trade_signals"].c.id == signal_id)
                .values({"status": SignalStatus.REJECTED})
            )
            db.commit()
            return {"success": False, "error": entry_result.error or "Entry order failed"}

        # Entry successful - create trade record
        trade = ExecutedTrade(
            signal_id=signal_id,
            symbol=signal.symbol,
            direction=signal.direction,
            entry_price=entry_result.avg_price or signal.entry_price,
            entry_quantity=entry_result.filled_qty or position_size,
            stop_loss_price=signal.stop_loss,
            take_profit_price=signal.take_profit,
            leverage=config.leverage,
            status=TradeStatus.OPEN,
        )
        db.add(trade)
        db.commit()
        db.refresh(trade)

        # Place SL and TP orders (in real trading)
        if not config.dry_run:
            order_manager.place_stop_loss_order(
                symbol=signal.symbol,
                side=exit_side,
                quantity=trade.entry_quantity,
                stop_price=signal.stop_loss,
            )
            order_manager.place_take_profit_order(
                symbol=signal.symbol,
                side=exit_side,
                quantity=trade.entry_quantity,
                take_profit_price=signal.take_profit,
            )

        logger.info(
            "Trade executed",
            signal_id=signal_id,
            trade_id=trade.id,
            symbol=signal.symbol,
            direction=signal.direction,
            entry_price=trade.entry_price,
            quantity=trade.entry_quantity,
        )

        return {"success": True, "trade": trade}


def close_position_by_id(
    trade_id: int,
    order_manager: OrderManager,
) -> Dict:
    """Close a position by trade ID."""
    with get_db() as db:
        trade = db.query(ExecutedTrade).filter(ExecutedTrade.id == trade_id).first()

        if not trade:
            return {"success": False, "error": "Trade not found"}

        if trade.status != TradeStatus.OPEN:
            return {"success": False, "error": f"Trade is not open (status: {trade.status})"}

        # Determine exit side (opposite of entry)
        exit_side = "SELL" if trade.direction == "long" else "BUY"

        # Get current price for P&L calculation
        try:
            current_price = order_manager.exchange.get_ticker_price(trade.symbol)
        except:
            current_price = trade.entry_price  # Fallback

        # Execute close
        result = order_manager.close_position(
            symbol=trade.symbol,
            quantity=trade.entry_quantity,
            side=exit_side,
        )

        if not result.success:
            return {"success": False, "error": result.error or "Close order failed"}

        # Calculate P&L
        if trade.direction == "long":
            pnl = (result.avg_price - trade.entry_price) * trade.entry_quantity * trade.leverage
        else:
            pnl = (trade.entry_price - result.avg_price) * trade.entry_quantity * trade.leverage

        # Update trade record
        trade.status = TradeStatus.CLOSED
        trade.exit_price = result.avg_price
        trade.exit_quantity = result.filled_qty
        trade.realized_pnl = pnl
        trade.closed_at = __import__("datetime").datetime.utcnow()

        db.commit()

        logger.info(
            "Position closed",
            trade_id=trade_id,
            symbol=trade.symbol,
            exit_price=result.avg_price,
            pnl=pnl,
        )

        return {
            "success": True,
            "exit_price": result.avg_price,
            "pnl": pnl,
        }
