"""Smart Position Management (TASK-5.1).

Implements institutional trade lifecycle management. The numbers below are the DEFAULT PositionPolicy
(shared.position_policy, E00); the manager reads the policy, so experiments can change them without editing this file:
1. Partial Take Profit (Partial TP):
   - TP1: Close 50% volume at R:R 1:1.
   - Breakeven: Immediately shift Stop Loss to entry price after TP1.
   - TP2: Close 30% volume at R:R 1:2.
   - TP3 / Runner: Remaining 20% managed by dynamic Trailing Stop.
2. Trailing Stop:
   - Dynamic trailing stop distance = 1.0 * ATR(14).
   - Follows highest high (long) or lowest low (short).
3. Time-Based Exit:
   - Closes position if stagnant for >= 2 hours with < 0.3% price action.
   - Tightens stops at daily session boundary (18:00 Almaty).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from shared.binance_client import BinanceFuturesClient
from shared.position_policy import PositionPolicy
from shared.timeutil import to_naive_utc
from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.price import snap_price
from shared.models import (
    ExecutedTrade,
    TradeStatus,
)
from shared.mq import RabbitMQClient, ROUTING_KEY_TRADE_CLOSED

logger = get_logger(__name__)


# The live manager has always closed a position that stagnates (>= 2 h and < 0.3 % move). The default PositionPolicy used by
# the outcome labels does NOT model that rule (E00 labels were made without it), so labels and live differ by exactly this
# rule until an experiment enables it in the policy.
LIVE_STAGNATION_HOURS = 2.0
LIVE_STAGNATION_MIN_MOVE_PCT = 0.3


def live_default_policy() -> PositionPolicy:
    return PositionPolicy(stagnation_exit_hours=LIVE_STAGNATION_HOURS, stagnation_min_move_pct=LIVE_STAGNATION_MIN_MOVE_PCT)


class SmartPositionManager:
    """Monitors and manages open positions according to a PositionPolicy (the same object the outcome labels use)."""

    def __init__(self, exchange: Optional[BinanceFuturesClient] = None, policy: Optional[PositionPolicy] = None):
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        self.policy = policy or live_default_policy()
        self._tick_sizes: Optional[dict[str, float]] = None
        if len(self.policy.partials) > 2:
            raise ValueError("the live manager tracks at most two partial take-profits (tp1_hit / tp2_hit columns)")
        if self.policy.entry_mode != "market":
            raise NotImplementedError("the live executor places market entries only")

    def tick_size(self, symbol: str) -> Optional[float]:
        """Price tick size from exchange info (cached); None when unavailable: levels are then not rounded."""
        if self._tick_sizes is None:
            try:
                info = self.exchange.get_exchange_info()
                self._tick_sizes = {
                    s["symbol"]: float(f["tickSize"])
                    for s in info.get("symbols", [])
                    for f in s.get("filters", [])
                    if f.get("filterType") == "PRICE_FILTER"
                }
            except Exception as e:
                logger.warning("Could not load tick sizes; trailing stop is not rounded", error=str(e))
                return None  # retried on the next call
        return self._tick_sizes.get(symbol)

    def get_symbol_atr(self, symbol: str) -> float:
        """Fetch 15m ATR(14) for dynamic trailing distance calculation."""
        try:
            klines = self.exchange.get_klines(symbol=symbol, interval="15m", limit=30)
            if not klines or len(klines) < 15:
                price = float(self.exchange.get_ticker_price(symbol))
                return price * 0.015  # Fallback 1.5%

            tr_list = []
            for i in range(1, len(klines)):
                high = float(klines[i]["high"])
                low = float(klines[i]["low"])
                prev_close = float(klines[i - 1]["close"])
                tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
                tr_list.append(tr)

            if len(tr_list) >= 14:
                return float(sum(tr_list[-14:]) / 14.0)

            price = float(klines[-1]["close"])
            return price * 0.015
        except Exception as e:
            logger.warning("Failed to calculate ATR, using 1.5% fallback", symbol=symbol, error=str(e))
            try:
                price = float(self.exchange.get_ticker_price(symbol))
                return price * 0.015
            except Exception:
                return 10.0
            logger.debug("Failed to calculate ATR for trailing stop", symbol=symbol, error=str(e))
            price = float(self.exchange.get_ticker_price(symbol))
            return price * 0.015

    def manage_positions(self, mq_client: Optional[RabbitMQClient] = None) -> list[dict[str, Any]]:
        """Evaluate and manage all open positions."""
        events_emitted = []

        with get_db() as db:
            open_trades = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
                .all()
            )

            if not open_trades:
                return []

            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

            for trade in open_trades:
                try:
                    current_price = float(self.exchange.get_ticker_price(trade.symbol))
                    atr_14 = self.get_symbol_atr(trade.symbol)
                    entry = trade.entry_price
                    sl = trade.stop_loss_price
                    direction = trade.direction.lower()
                    is_long = direction == "long"

                    # Initialize remaining quantity if not set
                    if trade.remaining_quantity is None:
                        trade.remaining_quantity = trade.entry_quantity

                    # Track highest/lowest price
                    if is_long:
                        trade.highest_price = max(trade.highest_price or current_price, current_price)
                    else:
                        trade.lowest_price = min(trade.lowest_price or current_price, current_price)

                    initial_risk = abs(entry - sl) if sl and abs(entry - sl) > 0 else (entry * 0.01)
                    current_move = (current_price - entry) if is_long else (entry - current_price)
                    rr_achieved = current_move / initial_risk

                    # -------------------------------------------------------------
                    # 1. Partial TP1 (Close 50% at R:R 1:1) + Move SL to Breakeven
                    # -------------------------------------------------------------
                    partials = self.policy.partials
                    if partials and rr_achieved >= partials[0][0] and not trade.tp1_hit and trade.remaining_quantity > 0:
                        qty_to_close = round(trade.entry_quantity * partials[0][1], 4)
                        qty_to_close = min(qty_to_close, trade.remaining_quantity)

                        # Realize 50% PnL
                        pnl_tp1 = ((current_price - entry) if is_long else (entry - current_price)) * qty_to_close
                        trade.partial_pnl += pnl_tp1
                        trade.remaining_quantity = max(0.0, round(trade.remaining_quantity - qty_to_close, 4))
                        trade.tp1_hit = True

                        # Shift SL to Breakeven
                        if self.policy.breakeven_after_first_partial:
                            trade.stop_loss_price = entry
                            trade.is_breakeven = True
                        if len(partials) == 1 and self.policy.trailing_enabled and self.policy.trail_after_last_partial:
                            trade.trailing_stop_active = True  # the first partial is also the last one

                        logger.info(
                            "TP1 filled and Breakeven set",
                            trade_id=trade.id,
                            symbol=trade.symbol,
                            qty_closed=qty_to_close,
                            partial_pnl=round(pnl_tp1, 2),
                            new_sl=entry,
                        )
                        events_emitted.append({
                            "type": "tp1_breakeven",
                            "trade_id": trade.id,
                            "symbol": trade.symbol,
                            "pnl": round(pnl_tp1, 2),
                        })

                    # -------------------------------------------------------------
                    # 2. Partial TP2 (Close 30% at R:R 1:2)
                    # -------------------------------------------------------------
                    if len(partials) > 1 and rr_achieved >= partials[1][0] and not trade.tp2_hit and trade.remaining_quantity > 0:
                        qty_to_close = round(trade.entry_quantity * partials[1][1], 4)
                        qty_to_close = min(qty_to_close, trade.remaining_quantity)

                        pnl_tp2 = ((current_price - entry) if is_long else (entry - current_price)) * qty_to_close
                        trade.partial_pnl += pnl_tp2
                        trade.remaining_quantity = max(0.0, round(trade.remaining_quantity - qty_to_close, 4))
                        trade.tp2_hit = True
                        if self.policy.trailing_enabled and self.policy.trail_after_last_partial:
                            trade.trailing_stop_active = True

                        logger.info(
                            "TP2 filled and Trailing Stop activated for runner (20%)",
                            trade_id=trade.id,
                            symbol=trade.symbol,
                            qty_closed=qty_to_close,
                            partial_pnl=round(pnl_tp2, 2),
                        )
                        events_emitted.append({
                            "type": "tp2_trailing_activated",
                            "trade_id": trade.id,
                            "symbol": trade.symbol,
                            "pnl": round(pnl_tp2, 2),
                        })

                    # -------------------------------------------------------------
                    # 3. Dynamic Trailing Stop (1.0 * ATR from extreme)
                    # -------------------------------------------------------------
                    if self.policy.trailing_enabled and (trade.trailing_stop_active or (rr_achieved >= self.policy.trail_activation_r)):
                        trail_distance = self.policy.trail_atr_mult * atr_14
                        if is_long:
                            candidate_trail = snap_price(trade.highest_price - trail_distance, self.tick_size(trade.symbol), "down")
                            if candidate_trail > (trade.stop_loss_price or 0.0):
                                trade.stop_loss_price = candidate_trail
                                trade.trailing_stop_price = candidate_trail
                                trade.trailing_stop_active = True
                                logger.info(
                                    "Trailing stop tightened (Long)",
                                    trade_id=trade.id,
                                    symbol=trade.symbol,
                                    new_stop=candidate_trail,
                                )
                        else:
                            candidate_trail = snap_price(trade.lowest_price + trail_distance, self.tick_size(trade.symbol), "up")
                            if trade.stop_loss_price is None or candidate_trail < trade.stop_loss_price:
                                trade.stop_loss_price = candidate_trail
                                trade.trailing_stop_price = candidate_trail
                                trade.trailing_stop_active = True
                                logger.info(
                                    "Trailing stop tightened (Short)",
                                    trade_id=trade.id,
                                    symbol=trade.symbol,
                                    new_stop=candidate_trail,
                                )

                    # -------------------------------------------------------------
                    # 4. Stop Loss / Trailing Stop Trigger Check
                    # -------------------------------------------------------------
                    sl_triggered = False
                    if is_long and trade.stop_loss_price and current_price <= trade.stop_loss_price:
                        sl_triggered = True
                    elif not is_long and trade.stop_loss_price and current_price >= trade.stop_loss_price:
                        sl_triggered = True

                    if sl_triggered:
                        exit_qty = trade.remaining_quantity or trade.entry_quantity
                        runner_pnl = ((current_price - entry) if is_long else (entry - current_price)) * exit_qty
                        total_pnl = trade.partial_pnl + runner_pnl

                        close_reason = (
                            "trailing_stop_hit" if trade.trailing_stop_active
                            else ("breakeven_hit" if trade.is_breakeven else "stop_loss_hit")
                        )

                        trade.status = TradeStatus.CLOSED.value
                        trade.exit_price = current_price
                        trade.exit_quantity = trade.entry_quantity
                        trade.exit_filled_at = now_utc
                        trade.closed_at = now_utc
                        trade.realized_pnl = round(total_pnl, 2)
                        notional = entry * trade.entry_quantity
                        trade.realized_pnl_percent = round((total_pnl / notional) * 100, 2) if notional else 0.0
                        trade.close_reason = close_reason

                        logger.info(
                            "Position closed on stop exit",
                            trade_id=trade.id,
                            symbol=trade.symbol,
                            reason=close_reason,
                            total_pnl=trade.realized_pnl,
                        )
                        events_emitted.append({
                            "type": "position_closed",
                            "trade_id": trade.id,
                            "symbol": trade.symbol,
                            "reason": close_reason,
                            "realized_pnl": trade.realized_pnl,
                        })
                        continue

                    # -------------------------------------------------------------
                    # 5. Time-Based Exit (Stagnant for >= 2 hours with < 0.3% move)
                    # -------------------------------------------------------------
                    opened_time = to_naive_utc(trade.entry_filled_at or trade.opened_at)
                    if opened_time and self.policy.stagnation_exit_hours is not None:
                        elapsed_seconds = (now_utc - opened_time).total_seconds()
                        move_pct = abs(current_price - entry) / entry
                        if elapsed_seconds >= self.policy.stagnation_exit_hours * 3600 and move_pct * 100 < self.policy.stagnation_min_move_pct:
                            exit_qty = trade.remaining_quantity or trade.entry_quantity
                            rem_pnl = ((current_price - entry) if is_long else (entry - current_price)) * exit_qty
                            total_pnl = trade.partial_pnl + rem_pnl

                            trade.status = TradeStatus.CLOSED.value
                            trade.exit_price = current_price
                            trade.exit_quantity = trade.entry_quantity
                            trade.exit_filled_at = now_utc
                            trade.closed_at = now_utc
                            trade.realized_pnl = round(total_pnl, 2)
                            notional = entry * trade.entry_quantity
                            trade.realized_pnl_percent = round((total_pnl / notional) * 100, 2) if notional else 0.0
                            trade.close_reason = "time_based_stagnant"

                            logger.info(
                                "Position closed due to stagnation (2h < 0.3% move)",
                                trade_id=trade.id,
                                symbol=trade.symbol,
                                elapsed_hours=round(elapsed_seconds / 3600, 1),
                                move_pct=round(move_pct * 100, 2),
                            )
                            events_emitted.append({
                                "type": "position_closed",
                                "trade_id": trade.id,
                                "symbol": trade.symbol,
                                "reason": "time_based_stagnant",
                                "realized_pnl": trade.realized_pnl,
                            })
                            continue

                except Exception as e:
                    logger.error("Error managing trade", trade_id=trade.id, symbol=trade.symbol, error=str(e))

            db.commit()

        return events_emitted
