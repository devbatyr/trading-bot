"""Signal outcome tracking and resolution."""

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from binance_bot.core.config import get_config
from binance_bot.core.database import (
    SignalOutcome,
    SignalOutcomeStatus,
    SignalStatus,
    TradeSignal,
    get_db,
)
from binance_bot.core.logger import logger


class SignalTracker:
    """Tracks and resolves outcomes for all signals (executed, rejected, expired)."""

    def __init__(self, exchange_client=None):
        """Initialize with exchange client."""
        self.config = get_config()
        self.exchange = exchange_client

    def resolve_expired_signals(self) -> List[Dict]:
        """Resolve all expired signals that haven't been recorded yet.

        For each expired signal, fetches price data in the tracking window
        and determines if TP was hit, SL was hit, or price stayed neutral.
        """
        results = []

        with get_db() as db:
            expired_signals = (
                db.query(TradeSignal)
                .filter(
                    TradeSignal.status != SignalStatus.EXECUTED,
                    TradeSignal.expires_at < datetime.utcnow(),
                    TradeSignal.outcome_recorded == False,
                )
                .all()
            )

            for signal in expired_signals:
                try:
                    result = self._resolve_single_signal(db, signal)
                    results.append(result)
                except Exception as e:
                    logger.error(
                        "Failed to resolve signal",
                        signal_id=signal.id,
                        symbol=signal.symbol,
                        error=str(e),
                    )

        return results

    def _resolve_single_signal(self, db, signal: TradeSignal) -> Dict:
        """Resolve a single expired signal."""
        symbol = signal.symbol
        entry = signal.entry_price
        sl = signal.stop_loss
        tp = signal.take_profit
        direction = signal.direction

        # Fetch klines from signal creation to expiration
        # Use 5m candles for precision
        start_ms = int(signal.created_at.timestamp() * 1000)
        end_ms = int(signal.expires_at.timestamp() * 1000)

        klines = []
        if self.exchange:
            try:
                klines = self.exchange.get_klines(
                    symbol=symbol,
                    interval="5m",
                    limit=500,
                    start_time=start_ms,
                    end_time=end_ms,
                )
            except Exception as e:
                logger.warning(
                    "Could not fetch klines for resolution",
                    symbol=symbol,
                    error=str(e),
                )

        outcome = SignalOutcomeStatus.NEUTRAL
        max_profit_pct = 0.0
        max_loss_pct = 0.0
        final_price = entry

        if klines:
            highs = [k["high"] for k in klines]
            lows = [k["low"] for k in klines]
            closes = [k["close"] for k in klines]

            highest = max(highs) if highs else entry
            lowest = min(lows) if lows else entry
            final_price = closes[-1] if closes else entry

            if direction == "long":
                max_profit_pct = ((highest - entry) / entry) * 100 if entry > 0 else 0
                max_loss_pct = ((lowest - entry) / entry) * 100 if entry > 0 else 0

                # Check if TP or SL was hit
                if highest >= tp:
                    outcome = SignalOutcomeStatus.TP_HIT
                elif lowest <= sl:
                    outcome = SignalOutcomeStatus.SL_HIT
            else:
                # Short direction
                max_profit_pct = ((entry - lowest) / entry) * 100 if entry > 0 else 0
                max_loss_pct = ((entry - highest) / entry) * 100 if entry > 0 else 0

                if lowest <= tp:
                    outcome = SignalOutcomeStatus.TP_HIT
                elif highest >= sl:
                    outcome = SignalOutcomeStatus.SL_HIT
        else:
            # Fallback: use current price
            if self.exchange:
                try:
                    final_price = self.exchange.get_ticker_price(symbol)
                    if direction == "long":
                        max_profit_pct = ((final_price - entry) / entry) * 100
                        max_loss_pct = max_profit_pct
                    else:
                        max_profit_pct = ((entry - final_price) / entry) * 100
                        max_loss_pct = max_profit_pct
                except Exception:
                    pass

        # Save outcome
        signal_outcome = SignalOutcome(
            signal_id=signal.id,
            outcome=outcome,
            max_profit_pct=round(max_profit_pct, 4),
            max_loss_pct=round(max_loss_pct, 4),
            final_price=final_price,
            window_hours=self.config.signal_tracking_window_hours,
            resolved_at=datetime.utcnow(),
        )
        db.add(signal_outcome)

        signal.outcome_recorded = True
        db.commit()

        logger.info(
            "Signal resolved",
            signal_id=signal.id,
            symbol=symbol,
            outcome=outcome,
            max_profit_pct=max_profit_pct,
            max_loss_pct=max_loss_pct,
        )

        return {
            "signal_id": signal.id,
            "symbol": symbol,
            "direction": direction,
            "outcome": outcome,
            "max_profit_pct": max_profit_pct,
            "max_loss_pct": max_loss_pct,
            "final_price": final_price,
        }

    def get_signal_accuracy_stats(self) -> Dict:
        """Get accuracy statistics for all resolved signals."""
        with get_db() as db:
            outcomes = db.query(SignalOutcome).all()

            if not outcomes:
                return {"total": 0}

            total = len(outcomes)
            tp_hits = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.TP_HIT)
            sl_hits = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.SL_HIT)
            neutrals = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.NEUTRAL)

            # By signal status
            executed_tp = 0
            executed_sl = 0
            missed_tp = 0
            missed_sl = 0
            missed_profit = 0.0

            for o in outcomes:
                signal = db.query(TradeSignal).filter(TradeSignal.id == o.signal_id).first()
                if not signal:
                    continue

                if signal.status == SignalStatus.EXECUTED:
                    if o.outcome == SignalOutcomeStatus.TP_HIT:
                        executed_tp += 1
                    elif o.outcome == SignalOutcomeStatus.SL_HIT:
                        executed_sl += 1
                else:
                    if o.outcome == SignalOutcomeStatus.TP_HIT:
                        missed_tp += 1
                        missed_profit += o.max_profit_pct or 0
                    elif o.outcome == SignalOutcomeStatus.SL_HIT:
                        missed_sl += 1

            return {
                "total": total,
                "tp_hit_pct": (tp_hits / total) * 100,
                "sl_hit_pct": (sl_hits / total) * 100,
                "neutral_pct": (neutrals / total) * 100,
                "executed_tp": executed_tp,
                "executed_sl": executed_sl,
                "missed_tp": missed_tp,
                "missed_sl": missed_sl,
                "missed_profit_pct": missed_profit,
                "avg_max_profit": sum(o.max_profit_pct or 0 for o in outcomes) / total,
                "avg_max_loss": sum(o.max_loss_pct or 0 for o in outcomes) / total,
            }

    def get_missed_signals_report(self) -> List[Dict]:
        """Get detailed report of missed signals (rejected/expired that were profitable)."""
        with get_db() as db:
            missed = (
                db.query(TradeSignal, SignalOutcome)
                .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(
                    TradeSignal.status.in_([SignalStatus.REJECTED, SignalStatus.EXPIRED]),
                    SignalOutcome.outcome == SignalOutcomeStatus.TP_HIT,
                )
                .order_by(SignalOutcome.resolved_at.desc())
                .all()
            )

            return [
                {
                    "signal_id": s.id,
                    "symbol": s.symbol,
                    "direction": s.direction,
                    "confidence": s.confidence_score,
                    "entry": s.entry_price,
                    "tp": s.take_profit,
                    "sl": s.stop_loss,
                    "max_profit_pct": o.max_profit_pct,
                    "resolved_at": o.resolved_at,
                }
                for s, o in missed
            ]
