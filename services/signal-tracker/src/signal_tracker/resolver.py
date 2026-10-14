"""Signal resolution logic."""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from shared.binance_client import BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.timeutil import to_epoch_seconds
from shared.models import (
    TradeSignal,
    SignalStatus,
    SignalOutcome,
    SignalOutcomeStatus,
)
from signal_tracker.feedback import FeedbackLoopService

logger = get_logger(__name__)


@dataclass
class ResolutionResult:
    """Result of signal resolution."""
    signal_id: int
    symbol: str
    direction: str
    outcome: str  # tp_hit, sl_hit, neutral
    max_profit_pct: float
    max_loss_pct: float
    final_price: float


class SignalResolver:
    """Resolves expired signals by checking price history."""

    def __init__(self, exchange: Optional[BinanceFuturesClient] = None):
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()

    def get_expired_signals(self) -> list[TradeSignal]:
        """Get signals that need resolution."""
        with get_db() as db:
            # Get approved/rejected/expired signals without outcomes
            signals = (
                db.query(TradeSignal)
                .outerjoin(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(
                    TradeSignal.status.in_([
                        SignalStatus.APPROVED.value,
                        SignalStatus.REJECTED.value,
                        SignalStatus.EXPIRED.value,
                    ]),
                    SignalOutcome.id == None,  # No outcome yet
                )
                .all()
            )

            # Also get pending signals that have expired
            expired_pending = (
                db.query(TradeSignal)
                .outerjoin(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(
                    TradeSignal.status == SignalStatus.PENDING.value,
                    TradeSignal.expires_at < datetime.utcnow(),
                    SignalOutcome.id == None,
                )
                .all()
            )

            return list(signals) + list(expired_pending)

    def resolve_signal(self, signal: TradeSignal) -> Optional[ResolutionResult]:
        """Resolve a single signal by checking price history."""
        try:
            # Get price history since signal creation
            window_hours = 4  # Default window

            # Calculate time range
            start_time = to_epoch_seconds(signal.created_at) * 1000
            end_time = start_time + (window_hours * 3600 * 1000)

            # Get klines
            klines = self.exchange.get_klines(
                symbol=signal.symbol,
                interval="15m",
                limit=500,  # Get enough data
            )

            if not klines:
                logger.warning("No klines data", signal_id=signal.id)
                return None

            # Filter klines within window (include candles that overlap with signal lifetime)
            window_klines = [
                k for k in klines
                if k.get("close_time", k["open_time"] + 15 * 60 * 1000) >= start_time and k["open_time"] <= end_time
            ]

            if not window_klines:
                logger.warning("No klines in window", signal_id=signal.id)
                return None

            # Check if TP or SL was hit
            entry = signal.entry_price
            tp = signal.take_profit
            sl = signal.stop_loss

            tp_hit = False
            sl_hit = False
            max_profit = 0.0
            max_loss = 0.0

            for k in window_klines:
                high = k["high"]
                low = k["low"]

                if signal.direction == "long":
                    # Check TP hit (high >= TP)
                    if not tp_hit and high >= tp:
                        tp_hit = True
                    # Check SL hit (low <= SL)
                    if not sl_hit and low <= sl:
                        sl_hit = True

                    # Calculate PnL
                    profit = ((high - entry) / entry) * 100
                    loss = ((low - entry) / entry) * 100

                else:  # short
                    # Check TP hit (low <= TP)
                    if not tp_hit and low <= tp:
                        tp_hit = True
                    # Check SL hit (high >= SL)
                    if not sl_hit and high >= sl:
                        sl_hit = True

                    # Calculate PnL (inverted for shorts)
                    profit = ((entry - low) / entry) * 100
                    loss = ((entry - high) / entry) * 100

                max_profit = max(max_profit, profit)
                max_loss = min(max_loss, loss)

            # Determine outcome
            if tp_hit and not sl_hit:
                outcome = SignalOutcomeStatus.TP_HIT.value
            elif sl_hit and not tp_hit:
                outcome = SignalOutcomeStatus.SL_HIT.value
            elif tp_hit and sl_hit:
                # Both hit - determine which came first (simplified: use price)
                final_price = window_klines[-1]["close"]
                if signal.direction == "long":
                    outcome = SignalOutcomeStatus.TP_HIT.value if final_price > entry else SignalOutcomeStatus.SL_HIT.value
                else:
                    outcome = SignalOutcomeStatus.TP_HIT.value if final_price < entry else SignalOutcomeStatus.SL_HIT.value
            else:
                # Neither hit - check final price
                final_price = window_klines[-1]["close"]
                profit_pct = abs((final_price - entry) / entry * 100)

                if profit_pct < 0.5:  # Less than 0.5% move
                    outcome = SignalOutcomeStatus.NEUTRAL.value
                elif (signal.direction == "long" and final_price > entry) or \
                     (signal.direction == "short" and final_price < entry):
                    outcome = SignalOutcomeStatus.TP_HIT.value
                else:
                    outcome = SignalOutcomeStatus.SL_HIT.value

            return ResolutionResult(
                signal_id=signal.id,
                symbol=signal.symbol,
                direction=signal.direction,
                outcome=outcome,
                max_profit_pct=round(max_profit, 2),
                max_loss_pct=round(max_loss, 2),
                final_price=window_klines[-1]["close"],
            )

        except Exception as e:
            logger.error("Failed to resolve signal", signal_id=signal.id, error=str(e))
            return None

    def save_outcome(self, result: ResolutionResult) -> bool:
        """Save resolution outcome to database."""
        try:
            with get_db() as db:
                # Classify decision quadrant (TASK-4.2)
                quadrant = FeedbackLoopService.classify_outcome_quadrant(
                    db=db,
                    signal_id=result.signal_id,
                    outcome=result.outcome,
                )

                # Create outcome
                outcome = SignalOutcome(
                    signal_id=result.signal_id,
                    outcome=result.outcome,
                    decision_quadrant=quadrant,
                    max_profit_pct=result.max_profit_pct,
                    max_loss_pct=result.max_loss_pct,
                    final_price=result.final_price,
                    resolved_at=datetime.utcnow(),
                )
                db.add(outcome)

                # Update signal
                signal = db.query(TradeSignal).filter(
                    TradeSignal.id == result.signal_id
                ).first()

                if signal:
                    signal.outcome_recorded = True

                db.commit()

                logger.info(
                    "Signal outcome saved",
                    signal_id=result.signal_id,
                    outcome=result.outcome,
                )

                return True

        except Exception as e:
            logger.error("Failed to save outcome", signal_id=result.signal_id, error=str(e))
            return False

    def resolve_all(self) -> list[ResolutionResult]:
        """Resolve all expired signals."""
        signals = self.get_expired_signals()
        results = []

        logger.info("Resolving signals", count=len(signals))

        for signal in signals:
            result = self.resolve_signal(signal)
            if result:
                if self.save_outcome(result):
                    results.append(result)

        logger.info("Resolution complete", resolved=len(results))
        return results

    def get_signal_accuracy_stats(self) -> dict:
        """Get signal accuracy statistics."""
        with get_db() as db:
            outcomes = db.query(SignalOutcome).all()

            if not outcomes:
                return {
                    "total": 0,
                    "tp_hit": 0,
                    "sl_hit": 0,
                    "neutral": 0,
                    "tp_hit_pct": 0,
                    "sl_hit_pct": 0,
                    "neutral_pct": 0,
                }

            total = len(outcomes)
            tp = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.TP_HIT.value)
            sl = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.SL_HIT.value)
            neutral = sum(1 for o in outcomes if o.outcome == SignalOutcomeStatus.NEUTRAL.value)

            return {
                "total": total,
                "tp_hit": tp,
                "sl_hit": sl,
                "neutral": neutral,
                "tp_hit_pct": round((tp / total) * 100, 1),
                "sl_hit_pct": round((sl / total) * 100, 1),
                "neutral_pct": round((neutral / total) * 100, 1),
            }

    def get_missed_signals_report(self) -> list[dict]:
        """Get report of rejected signals that were profitable."""
        with get_db() as db:
            rejected_profitable = (
                db.query(TradeSignal, SignalOutcome)
                .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(
                    TradeSignal.status == SignalStatus.REJECTED.value,
                    SignalOutcome.outcome == SignalOutcomeStatus.TP_HIT.value,
                )
                .all()
            )

            return [
                {
                    "signal_id": signal.id,
                    "symbol": signal.symbol,
                    "direction": signal.direction,
                    "confidence": signal.confidence_score,
                    "max_profit_pct": outcome.max_profit_pct,
                }
                for signal, outcome in rejected_profitable
            ]
