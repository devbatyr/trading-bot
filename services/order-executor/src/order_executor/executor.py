"""Order execution logic."""

from datetime import datetime
from typing import Optional

from shared.binance_client import BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.models import TradeSignal, ExecutedTrade, TradeStatus, SignalStatus

logger = get_logger(__name__)


class OrderExecutor:
    """Executes trades on Binance Futures."""

    def __init__(self, exchange: Optional[BinanceFuturesClient] = None):
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        # Why the last execute_signal returned None: ("risk_manager", reason) or ("execution_error", detail)
        self.last_failure: Optional[tuple[str, str]] = None

    def calculate_position_size(
        self,
        symbol: str,
        entry_price: float,
        stop_loss: float,
        account_balance: Optional[float] = None,
    ) -> float:
        """Calculate position size based on risk parameters."""
        try:
            if account_balance is None:
                balance = self.exchange.get_account_balance("USDT")
                account_balance = balance["available_balance"]

            # Risk amount in USDT (dynamic from Redis /settings or config)
            risk_pct = self.config.risk_per_trade
            try:
                import redis
                r = redis.from_url(self.config.redis_url, decode_responses=True)
                val = r.get("trading:settings:risk_pct")
                if val:
                    risk_pct = float(val) / 100.0
            except Exception:
                pass
            risk_amount = account_balance * risk_pct

            # Risk per unit
            risk_per_unit = abs(entry_price - stop_loss)

            if risk_per_unit == 0:
                logger.warning("Stop loss equals entry price, using default 1%")
                risk_per_unit = entry_price * 0.01

            # Position size in base asset (BTC, ETH, etc.)
            position_size = risk_amount / risk_per_unit

            # Get symbol info for precision
            # Note: This would need exchange_info from Binance client
            # For now, round to reasonable precision
            position_size = round(position_size, 3)

            logger.info(
                "Position sizing calculated",
                symbol=symbol,
                risk_amount=risk_amount,
                position_size=position_size,
                entry_price=entry_price,
                stop_loss=stop_loss,
            )

            return position_size

        except Exception as e:
            logger.error("Failed to calculate position size", error=str(e))
            # Fallback to minimum size
            return 0.001

    def execute_signal(self, signal_id: int, size_factor: float = 1.0) -> Optional[ExecutedTrade]:
        """Execute a signal: entry + SL + TP orders. On None, ``last_failure`` tells why (if known)."""
        self.last_failure = None
        # size_factor from the selector scales the position DOWN after the risk manager; > 1 is clamped to 1 so the
        # resulting risk never exceeds risk_per_trade.
        if size_factor is None or size_factor != size_factor or size_factor <= 0:
            self.last_failure = ("selector", f"invalid size_factor {size_factor!r}")
            return None
        size_factor = min(size_factor, 1.0)
        try:
            with get_db() as db:
                signal = db.query(TradeSignal).filter(
                    TradeSignal.id == signal_id
                ).first()

                if not signal:
                    logger.error("Signal not found", signal_id=signal_id)
                    return None

                if signal.status != SignalStatus.APPROVED.value:
                    logger.warning(
                        "Signal not approved",
                        signal_id=signal_id,
                        status=signal.status,
                    )
                    return None

                # Portfolio Risk Manager validation (TASK-5.2)
                balance_info = self.exchange.get_account_balance("USDT")
                account_balance = float(balance_info.get("available_balance", 1000.0))

                # Calculate base position size
                raw_position_size = self.calculate_position_size(
                    symbol=signal.symbol,
                    entry_price=signal.entry_price,
                    stop_loss=signal.stop_loss,
                    account_balance=account_balance,
                )
                proposed_notional = raw_position_size * signal.entry_price

                from order_executor.risk_manager import PortfolioRiskManager
                risk_mgr = PortfolioRiskManager()
                is_valid, rejection_reason, size_multiplier = risk_mgr.validate_order(
                    signal=signal,
                    account_balance=account_balance,
                    proposed_notional=proposed_notional,
                )

                if not is_valid:
                    logger.warning(
                        "Order rejected by PortfolioRiskManager",
                        signal_id=signal_id,
                        symbol=signal.symbol,
                        reason=rejection_reason,
                    )
                    self.last_failure = ("risk_manager", str(rejection_reason))
                    return None

                position_size = round(raw_position_size * size_multiplier * size_factor, 4)

                # Set leverage
                try:
                    self.exchange.set_leverage(signal.symbol, signal.leverage or self.config.leverage)
                except Exception as e:
                    logger.warning("Failed to set leverage", error=str(e))

                # Determine side
                side = "BUY" if signal.direction == "long" else "SELL"
                sl_side = "SELL" if signal.direction == "long" else "BUY"

                # Place entry order
                logger.info(
                    "Placing entry order",
                    signal_id=signal_id,
                    symbol=signal.symbol,
                    side=side,
                    quantity=position_size,
                )

                entry_order = self.exchange.place_market_order(
                    symbol=signal.symbol,
                    side=side,
                    quantity=position_size,
                )

                # Place stop loss order
                logger.info(
                    "Placing stop loss order",
                    signal_id=signal_id,
                    symbol=signal.symbol,
                    side=sl_side,
                    stop_price=signal.stop_loss,
                )

                sl_order = self.exchange.place_stop_loss_order(
                    symbol=signal.symbol,
                    side=sl_side,
                    quantity=position_size,
                    stop_price=signal.stop_loss,
                )

                # Place take profit order
                logger.info(
                    "Placing take profit order",
                    signal_id=signal_id,
                    symbol=signal.symbol,
                    side=sl_side,
                    stop_price=signal.take_profit,
                )

                tp_order = self.exchange.place_take_profit_order(
                    symbol=signal.symbol,
                    side=sl_side,
                    quantity=position_size,
                    stop_price=signal.take_profit,
                )

                # Get actual fill price
                avg_price = float(entry_order.get("avgPrice", signal.entry_price))
                executed_qty = float(entry_order.get("executedQty", position_size))

                # Calculate margin used
                margin_used = (avg_price * executed_qty) / (signal.leverage or self.config.leverage)

                # Create trade record
                trade = ExecutedTrade(
                    signal_id=signal.id,
                    symbol=signal.symbol,
                    direction=signal.direction,
                    status=TradeStatus.OPEN.value,
                    entry_order_id=str(entry_order.get("orderId", "unknown")),
                    entry_price=avg_price,
                    entry_quantity=executed_qty,
                    entry_filled_at=datetime.utcnow(),
                    stop_loss_order_id=str(sl_order.get("orderId", "unknown")),
                    stop_loss_price=signal.stop_loss,
                    take_profit_order_id=str(tp_order.get("orderId", "unknown")),
                    take_profit_price=signal.take_profit,
                    leverage=signal.leverage or self.config.leverage,
                    margin_used=margin_used,
                    remaining_quantity=executed_qty,
                    partial_pnl=0.0,
                    highest_price=avg_price,
                    lowest_price=avg_price,
                )

                db.add(trade)
                db.flush()  # Get ID

                # Update signal status
                signal.status = SignalStatus.EXECUTED.value
                signal.executed_at = datetime.utcnow()
                signal.executed_trade_id = trade.id
                signal.position_size = executed_qty

                db.commit()

                logger.info(
                    "Trade executed successfully",
                    signal_id=signal_id,
                    trade_id=trade.id,
                    symbol=signal.symbol,
                    entry_price=avg_price,
                )

                return trade

        except Exception as e:
            logger.error("Failed to execute signal", signal_id=signal_id, error=str(e))
            self.last_failure = ("execution_error", str(e))
            return None

    def close_position(
        self,
        trade_id: int,
        close_reason: Optional[str] = None,
        closed_by_user_id: Optional[int] = None,
        manually_closed: bool = False,
    ) -> Optional[dict]:
        """Close an open position."""
        try:
            with get_db() as db:
                trade = db.query(ExecutedTrade).filter(
                    ExecutedTrade.id == trade_id,
                    ExecutedTrade.status == TradeStatus.OPEN.value,
                ).first()

                if not trade:
                    logger.error("Open trade not found", trade_id=trade_id)
                    return None

                if self.config.dry_run:
                    # Simulate close at current market price (no real exchange call)
                    exit_price = float(self.exchange.get_ticker_price(trade.symbol))
                    exit_qty = float(trade.entry_quantity or 0)
                    order_id = f"dry-run-close-{trade_id}"
                else:
                    # Real close on Binance
                    result = self.exchange.close_position(trade.symbol)
                    exit_price = float(result.get("avgPrice", 0))
                    exit_qty = float(result.get("executedQty", trade.entry_quantity or 0))
                    order_id = str(result.get("orderId", "unknown"))

                # Calculate P&L
                if trade.direction == "long":
                    realized_pnl = (exit_price - trade.entry_price) * exit_qty
                else:
                    realized_pnl = (trade.entry_price - exit_price) * exit_qty

                notional = trade.entry_price * exit_qty
                realized_pnl_percent = (realized_pnl / notional) * 100 if notional else 0.0

                # Update trade
                trade.status = TradeStatus.CLOSED.value
                trade.exit_order_id = order_id
                trade.exit_price = exit_price
                trade.exit_quantity = exit_qty
                trade.exit_filled_at = datetime.utcnow()
                trade.realized_pnl = realized_pnl
                trade.realized_pnl_percent = realized_pnl_percent
                trade.manually_closed = manually_closed
                trade.close_reason = close_reason
                trade.closed_by_user_id = closed_by_user_id

                db.commit()

                logger.info(
                    "Position closed",
                    trade_id=trade_id,
                    symbol=trade.symbol,
                    realized_pnl=realized_pnl,
                )

                return {
                    "trade_id": trade_id,
                    "signal_id": trade.signal_id,
                    "symbol": trade.symbol,
                    "direction": trade.direction,
                    "exit_price": exit_price,
                    "realized_pnl": realized_pnl,
                    "realized_pnl_percent": realized_pnl_percent,
                }

        except Exception as e:
            logger.error("Failed to close position", trade_id=trade_id, error=str(e))
            return None
