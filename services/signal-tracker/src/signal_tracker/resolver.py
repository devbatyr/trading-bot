"""Signal outcome labelling: every signal the scanner produced gets an R-multiple label.

The label comes from ``shared.labeling.label_outcome`` (the same function the replay engine uses) and is written
once the signal's horizon has fully passed. Signals are labelled whatever happened to them afterwards: pending,
expired, rejected (any reason), approved or executed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd

from shared.binance_client import BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.labeling import OutcomeLabel, label_outcome
from shared.position_policy import PositionPolicy
from shared.scanner_config import ScannerConfig, load_scanner_config
from shared.logger import get_logger
from shared.models import (
    TradeSignal,
    SignalOutcome,
    SignalOutcomeStatus,
)
from shared.timeutil import to_naive_utc, utcnow_naive
from signal_tracker.feedback import FeedbackLoopService

logger = get_logger(__name__)


@dataclass
class ResolutionResult:
    """Result of signal resolution."""
    signal_id: int
    symbol: str
    direction: str
    outcome: str  # tp_hit, sl_hit, neutral
    label: OutcomeLabel
    max_profit_pct: float
    max_loss_pct: float
    final_price: float


class SignalResolver:
    """Labels signals whose horizon has passed."""

    def __init__(self, exchange: Optional[BinanceFuturesClient] = None, scanner_config: Optional[ScannerConfig] = None):
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        self.scanner_config = scanner_config or load_scanner_config()  # SCANNER_CONFIG_PATH; unset = defaults (E00)
        if self.scanner_config.direction_override is not None:
            raise ValueError("direction_override is a replay-only control and must not be used by live services")

    @property
    def horizon_hours(self) -> int:
        return self.scanner_config.horizon(self.config.signal_tracking_window_hours)

    def get_expired_signals(self, now: Optional[datetime] = None) -> list[TradeSignal]:
        """Signals without an outcome whose horizon is fully in the past (naive-UTC ``now``)."""
        now = now or utcnow_naive()
        cutoff = now - timedelta(hours=self.horizon_hours)
        with get_db() as db:
            return list(
                db.query(TradeSignal)
                .outerjoin(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(
                    SignalOutcome.id == None,  # noqa: E711  no outcome yet
                    TradeSignal.signal_ts != None,  # noqa: E711  only signals carrying their analysis time
                    TradeSignal.signal_ts <= cutoff,
                )
                .order_by(TradeSignal.signal_ts)
                .all()
            )

    @staticmethod
    def _atr(signal: TradeSignal) -> float:
        atr = (signal.indicators or {}).get("atr")
        if atr:
            return float(atr)
        atr_pct = (signal.card_inputs or {}).get("atr_pct")
        return float(atr_pct) / 100.0 * float(signal.entry_price) if atr_pct else 0.0

    def resolve_signal(self, signal: TradeSignal) -> Optional[ResolutionResult]:
        """Fetch the label-timeframe bars after signal_ts and label the signal; None if the data is not complete."""
        try:
            signal_ts = to_naive_utc(signal.signal_ts).replace(tzinfo=timezone.utc)
            start_ms = int(signal_ts.timestamp() * 1000)
            end_ms = start_ms + self.horizon_hours * 3_600_000
            cfg = self.scanner_config
            klines = self.exchange.get_klines(
                symbol=signal.symbol, interval=cfg.label_tf, limit=self.horizon_hours * 3_600_000 // cfg.label_bar_ms + 2,
                start_time=start_ms, end_time=end_ms,
            )
            if not klines:
                logger.warning("No klines for labelling", signal_id=signal.id)
                return None

            label = label_outcome(
                direction=signal.direction,
                entry=float(signal.entry_price),
                sl=float(signal.stop_loss),
                tp=float(signal.take_profit),
                atr=self._atr(signal),
                bars_after=pd.DataFrame(klines),
                horizon_hours=self.horizon_hours,
                fees=self.config.taker_fee_rate,
                signal_ts=signal_ts,
                policy=cfg.position_policy if cfg.position_policy != PositionPolicy() else None,  # None: fees from TAKER_FEE_RATE
                bar_ms=cfg.label_bar_ms,
            )
            if label is None:
                logger.warning("Label window incomplete, will retry", signal_id=signal.id)
                return None

            entry, risk = float(signal.entry_price), abs(float(signal.entry_price) - float(signal.stop_loss))
            risk_pct = risk / entry * 100
            return ResolutionResult(
                signal_id=signal.id,
                symbol=signal.symbol,
                direction=signal.direction,
                outcome=label.outcome,
                label=label,
                max_profit_pct=round(label.mfe_r * risk_pct, 2),
                max_loss_pct=round(label.mae_r * risk_pct, 2),
                final_price=float(klines[-1]["close"]),
            )
        except Exception as e:
            logger.error("Failed to resolve signal", signal_id=signal.id, error=str(e))
            return None

    def save_outcome(self, result: ResolutionResult) -> bool:
        """Save the label and the decision quadrant."""
        try:
            with get_db() as db:
                quadrant = FeedbackLoopService.classify_outcome_quadrant(
                    db=db, signal_id=result.signal_id, outcome=result.outcome,
                )
                label = result.label
                db.add(SignalOutcome(
                    signal_id=result.signal_id,
                    outcome=result.outcome,
                    decision_quadrant=quadrant,
                    max_profit_pct=result.max_profit_pct,
                    max_loss_pct=result.max_loss_pct,
                    final_price=result.final_price,
                    window_hours=label.horizon_hours,
                    resolved_at=utcnow_naive(),
                    r_multiple=label.r_multiple,
                    mfe_r=label.mfe_r,
                    mae_r=label.mae_r,
                    bars_to_outcome=label.bars_to_outcome,
                    horizon_hours=label.horizon_hours,
                    ambiguous_bar=label.ambiguous_bar,
                    fees_r=label.fees_r,
                    reach_1r=label.reach_1r,
                    taker_fills=label.taker_fills,
                    maker_fills=label.maker_fills,
                    taker_notional_r=label.taker_notional_r,
                    maker_notional_r=label.maker_notional_r,
                ))
                signal = db.query(TradeSignal).filter(TradeSignal.id == result.signal_id).first()
                if signal:
                    signal.outcome_recorded = True
                db.commit()
                logger.info("Signal outcome saved", signal_id=result.signal_id, outcome=result.outcome,
                            r_multiple=label.r_multiple, quadrant=quadrant)
                return True
        except Exception as e:
            logger.error("Failed to save outcome", signal_id=result.signal_id, error=str(e))
            return False

    def resolve_all(self) -> list[ResolutionResult]:
        """Label every signal whose horizon has passed."""
        signals = self.get_expired_signals()
        results = []
        logger.info("Labelling signals", count=len(signals))
        for signal in signals:
            result = self.resolve_signal(signal)
            if result and self.save_outcome(result):
                results.append(result)
        logger.info("Labelling complete", labelled=len(results))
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
        """Signals the selector rejected that would have hit the take-profit (missed_opportunity quadrant)."""
        with get_db() as db:
            rows = (
                db.query(TradeSignal, SignalOutcome)
                .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                .filter(SignalOutcome.decision_quadrant == "missed_opportunity")
                .all()
            )
            return [
                {
                    "signal_id": signal.id,
                    "symbol": signal.symbol,
                    "direction": signal.direction,
                    "confidence": signal.confidence_score,
                    "max_profit_pct": outcome.max_profit_pct,
                    "r_multiple": outcome.r_multiple,
                }
                for signal, outcome in rows
            ]
