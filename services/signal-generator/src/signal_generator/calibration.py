"""Dynamic self-calibration engine for thresholds and scoring weights (TASK-4.3).

Periodically evaluates win rate, false positives, and trader actions to adjust:
- min_confidence (within bounds [70.0, 90.0])
- base_sl_multiplier (within bounds [1.2, 2.5])
- category weights in WeightedScoringEngine

Safety constraint: No single parameter may change by more than +/- 15% per run.
All adjustments are audited in the calibration_logs table.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from shared.database import get_db
from shared.logger import get_logger
from shared.models import (
    CalibrationLog,
    SignalOutcome,
    SignalOutcomeStatus,
    TradeSignal,
    TraderAction,
)
from signal_generator.config import service_config
from signal_generator.indicators.volatility import VolatilityAnalyzer
from signal_generator.ml.preference_model import get_preference_model
from signal_generator.scoring import WeightedScoringEngine

logger = get_logger(__name__)

# Safety constants
MAX_CHANGE_PCT = 15.0  # Maximum +/- 15% shift per calibration iteration
MIN_CONFIDENCE_LOWER_BOUND = 70.0
MIN_CONFIDENCE_UPPER_BOUND = 90.0
SL_MULTIPLIER_LOWER_BOUND = 1.2
SL_MULTIPLIER_UPPER_BOUND = 2.5


def clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def safe_step(old_val: float, target_val: float, max_pct: float = MAX_CHANGE_PCT) -> tuple[float, float]:
    """Calculate safely bounded new value and percentage change."""
    max_delta = abs(old_val) * (max_pct / 100.0)
    delta = target_val - old_val
    clamped_delta = max(-max_delta, min(max_delta, delta))
    new_val = old_val + clamped_delta
    pct_change = (clamped_delta / old_val * 100.0) if old_val != 0 else 0.0
    return round(new_val, 4), round(pct_change, 2)


class AutoCalibrator:
    """Orchestrates dynamic calibration of platform parameters."""

    def __init__(self) -> None:
        pass

    def get_current_parameters(self) -> dict[str, Any]:
        """Return currently active trading parameters."""
        weights = WeightedScoringEngine.get_weights()
        return {
            "min_confidence": service_config.min_confidence,
            "base_sl_multiplier": VolatilityAnalyzer.BASE_SL_MULTIPLIER,
            "weights": weights,
        }

    def fetch_recent_metrics(self, days: int = 14) -> dict[str, Any]:
        """Calculate recent performance metrics from signal outcomes."""
        with get_db() as db:
            since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
            outcomes = (
                db.query(SignalOutcome, TradeSignal)
                .join(TradeSignal, SignalOutcome.signal_id == TradeSignal.id)
                .filter(SignalOutcome.resolved_at >= since)
                .all()
            )

            total_signals = len(outcomes)
            tp_hits = 0
            sl_hits = 0
            neutrals = 0
            premature_sl_count = 0

            for outcome, signal in outcomes:
                if outcome.outcome == SignalOutcomeStatus.TP_HIT.value:
                    tp_hits += 1
                elif outcome.outcome == SignalOutcomeStatus.SL_HIT.value:
                    sl_hits += 1
                    # Check premature stopout (< 0.3% max profit before hitting SL)
                    if outcome.max_profit_pct is not None and outcome.max_profit_pct < 0.3:
                        premature_sl_count += 1
                else:
                    neutrals += 1

            decisive_trades = tp_hits + sl_hits
            winrate = (tp_hits / decisive_trades * 100.0) if decisive_trades > 0 else 50.0
            premature_rate = (premature_sl_count / sl_hits * 100.0) if sl_hits > 0 else 0.0

            # Trader actions count
            actions_count = (
                db.query(TraderAction)
                .filter(TraderAction.created_at >= since)
                .count()
            )

            return {
                "evaluation_window_days": days,
                "total_outcomes": total_signals,
                "tp_hits": tp_hits,
                "sl_hits": sl_hits,
                "neutral_count": neutrals,
                "winrate": round(winrate, 1),
                "premature_sl_rate": round(premature_rate, 1),
                "recent_actions_count": actions_count,
            }

    def run_calibration(self, auto: bool = True) -> list[dict[str, Any]]:
        """Run calibration routine and commit adjustments within safety boundaries."""
        metrics = self.fetch_recent_metrics()
        logs_created: list[dict[str, Any]] = []

        logger.info("Starting auto-calibration run", metrics=metrics)

        with get_db() as db:
            # 1. Calibrate min_confidence
            old_conf = float(service_config.min_confidence)
            winrate = metrics["winrate"]
            total_decisive = metrics["tp_hits"] + metrics["sl_hits"]

            # Strategy: if win rate is strong (> 60%), lower threshold slightly to capture more setups.
            # If win rate is low (< 50%), increase threshold to filter strictly.
            target_conf = old_conf
            conf_reason = "Winrate in neutral band (50-60%), min_confidence kept stable."

            if total_decisive >= 10:
                if winrate >= 62.0:
                    target_conf = old_conf - 2.0  # soften filter
                    conf_reason = f"High recent winrate ({winrate}%), safely lowering min_confidence to increase signal capture."
                elif winrate < 50.0:
                    target_conf = old_conf + 3.0  # tighten filter
                    conf_reason = f"Low recent winrate ({winrate}%), increasing min_confidence to filter low-probability setups."

            target_conf = clamp(target_conf, MIN_CONFIDENCE_LOWER_BOUND, MIN_CONFIDENCE_UPPER_BOUND)
            new_conf, conf_change_pct = safe_step(old_conf, target_conf, MAX_CHANGE_PCT)

            if abs(new_conf - old_conf) >= 0.1:
                service_config.min_confidence = new_conf
                log_entry = CalibrationLog(
                    parameter_name="min_confidence",
                    old_value=old_conf,
                    new_value=new_conf,
                    change_pct=conf_change_pct,
                    reason=conf_reason,
                    auto_calibrated=auto,
                    metrics_snapshot=metrics,
                )
                db.add(log_entry)
                logs_created.append({
                    "parameter": "min_confidence",
                    "old_value": old_conf,
                    "new_value": new_conf,
                    "change_pct": conf_change_pct,
                    "reason": conf_reason,
                })

            # 2. Calibrate base_sl_multiplier
            old_sl = VolatilityAnalyzer.BASE_SL_MULTIPLIER
            premature_rate = metrics["premature_sl_rate"]
            target_sl = old_sl
            sl_reason = "Stop loss premature exit rate is normal."

            if metrics["sl_hits"] >= 5:
                if premature_rate > 55.0:
                    target_sl = old_sl * 1.10  # widen SL to avoid noise stopouts
                    sl_reason = f"High premature stopout rate ({premature_rate}%), widening SL multiplier to absorb volatility."
                elif premature_rate < 25.0 and winrate >= 60.0:
                    target_sl = old_sl * 0.95  # tighten risk
                    sl_reason = f"Clean price action with low premature stopouts ({premature_rate}%), tightening SL to improve R:R."

            target_sl = clamp(target_sl, SL_MULTIPLIER_LOWER_BOUND, SL_MULTIPLIER_UPPER_BOUND)
            new_sl, sl_change_pct = safe_step(old_sl, target_sl, MAX_CHANGE_PCT)

            if abs(new_sl - old_sl) >= 0.05:
                VolatilityAnalyzer.set_base_sl_multiplier(new_sl)
                log_entry = CalibrationLog(
                    parameter_name="base_sl_multiplier",
                    old_value=old_sl,
                    new_value=new_sl,
                    change_pct=sl_change_pct,
                    reason=sl_reason,
                    auto_calibrated=auto,
                    metrics_snapshot=metrics,
                )
                db.add(log_entry)
                logs_created.append({
                    "parameter": "base_sl_multiplier",
                    "old_value": old_sl,
                    "new_value": new_sl,
                    "change_pct": sl_change_pct,
                    "reason": sl_reason,
                })

            # 3. Calibrate Category Weights using ML Feature Importances
            pref_model = get_preference_model()
            importances = pref_model.get_feature_importances()
            current_weights = WeightedScoringEngine.get_weights()

            # Map features to categories
            cat_importance_scores = {
                "trend": importances.get("higher_tf_trend", 0.1) + importances.get("direction", 0.1),
                "momentum": importances.get("confidence_score", 0.1) + importances.get("technical_score", 0.1),
                "volatility": importances.get("risk_reward_ratio", 0.1) + importances.get("confluence_count", 0.1),
                "volume": importances.get("open_positions_count", 0.05) + importances.get("daily_pnl", 0.05),
                "microstructure": importances.get("funding_rate", 0.05) + importances.get("btc_correlation", 0.05),
            }

            total_cat_imp = sum(cat_importance_scores.values()) or 1.0
            target_weights = {
                cat: round(score / total_cat_imp, 4)
                for cat, score in cat_importance_scores.items()
            }

            new_weights = {}
            for cat, old_w in current_weights.items():
                target_w = target_weights.get(cat, old_w)
                new_w, w_change_pct = safe_step(old_w, target_w, MAX_CHANGE_PCT)
                new_weights[cat] = new_w

                if abs(new_w - old_w) >= 0.01:
                    log_entry = CalibrationLog(
                        parameter_name=f"weight_{cat}",
                        old_value=old_w,
                        new_value=new_w,
                        change_pct=w_change_pct,
                        reason=f"Calibrated {cat} weight based on ML feature utility.",
                        auto_calibrated=auto,
                        metrics_snapshot={"importance": target_weights.get(cat)},
                    )
                    db.add(log_entry)
                    logs_created.append({
                        "parameter": f"weight_{cat}",
                        "old_value": old_w,
                        "new_value": new_w,
                        "change_pct": w_change_pct,
                        "reason": f"Adjusted {cat} weight.",
                    })

            # Re-normalize and set
            WeightedScoringEngine.set_weights(
                trend=new_weights.get("trend", 0.30),
                momentum=new_weights.get("momentum", 0.25),
                volatility=new_weights.get("volatility", 0.15),
                volume=new_weights.get("volume", 0.15),
                microstructure=new_weights.get("microstructure", 0.15),
            )

            db.commit()

        logger.info(
            "Auto-calibration finished",
            adjustments_count=len(logs_created),
            current_parameters=self.get_current_parameters(),
        )
        return logs_created

    @staticmethod
    def get_history(limit: int = 50) -> list[dict[str, Any]]:
        """Return history of calibration adjustments from audit logs."""
        with get_db() as db:
            logs = (
                db.query(CalibrationLog)
                .order_by(CalibrationLog.created_at.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "id": l.id,
                    "parameter_name": l.parameter_name,
                    "old_value": l.old_value,
                    "new_value": l.new_value,
                    "change_pct": l.change_pct,
                    "reason": l.reason,
                    "auto_calibrated": l.auto_calibrated,
                    "metrics_snapshot": l.metrics_snapshot,
                    "created_at": l.created_at.isoformat() if l.created_at else None,
                }
                for l in logs
            ]


_calibrator_instance: Optional[AutoCalibrator] = None


def get_calibrator() -> AutoCalibrator:
    """Singleton accessor for AutoCalibrator."""
    global _calibrator_instance
    if _calibrator_instance is None:
        _calibrator_instance = AutoCalibrator()
    return _calibrator_instance
