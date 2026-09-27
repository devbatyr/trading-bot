"""Learning, feedback loop, and self-calibration API router (Phase 4)."""

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

from shared.database import get_db
from shared.feedback import FeedbackLoopService
from shared.logger import get_logger
from shared.models import CalibrationLog, TraderAction, TradeSignal

logger = get_logger(__name__)

router = APIRouter()


@router.get("/feedback")
async def get_feedback_metrics(days: Optional[int] = Query(None, description="Filter last N days")):
    """Get 4-quadrant decision matrix, saved capital, and missed profits (TASK-4.2)."""
    try:
        summary = FeedbackLoopService.get_summary(days=days)
        return {
            "evaluation_period_days": days or "all_time",
            "decision_matrix": {
                "true_positives": summary.true_positives,
                "false_positives": summary.false_positives,
                "missed_opportunities": summary.missed_opportunities,
                "correct_rejections": summary.correct_rejections,
                "neutral": summary.neutral_count,
                "total_evaluated": summary.total_evaluated,
            },
            "financial_impact": {
                "saved_capital_pct": summary.saved_capital_pct,
                "missed_profit_pct": summary.missed_profit_pct,
                "net_decision_alpha_pct": summary.net_decision_alpha_pct,
            },
            "winrate_metrics": {
                "algo_raw_winrate_pct": summary.algo_raw_winrate,
                "trader_filtered_winrate_pct": summary.trader_filtered_winrate,
                "filter_precision_pct": summary.filter_precision,
            },
            "reason_breakdown": summary.reason_breakdown,
            "symbol_breakdown": summary.symbol_breakdown,
        }
    except Exception as e:
        logger.error("Failed to compute feedback metrics", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/feedback/backfill")
async def backfill_feedback_quadrants():
    """Backfill missing decision quadrants in historical signal outcomes."""
    try:
        count = FeedbackLoopService.backfill_all_quadrants()
        return {"status": "success", "backfilled_count": count}
    except Exception as e:
        logger.error("Backfill failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/preference")
async def get_preference_status():
    """Get trader preference learning dataset and model status (TASK-4.1)."""
    try:
        with get_db() as db:
            approved = (
                db.query(TraderAction)
                .filter(TraderAction.action_type == "signal_approved")
                .count()
            )
            rejected = (
                db.query(TraderAction)
                .filter(TraderAction.action_type == "signal_rejected")
                .count()
            )
            total = approved + rejected

            approval_rate = (approved / total * 100.0) if total > 0 else 0.0

            return {
                "samples_count": total,
                "approved_count": approved,
                "rejected_count": rejected,
                "approval_rate_pct": round(approval_rate, 1),
                "min_required_samples_for_full_training": 200,
                "is_warmup": total < 200,
                "target_metric": "ROC-AUC > 0.70",
                "features_monitored": [
                    "technical_score",
                    "confidence_score",
                    "risk_reward_ratio",
                    "direction",
                    "higher_tf_trend",
                    "confluence_count",
                    "funding_rate",
                    "btc_correlation",
                    "hour_of_day",
                    "day_of_week",
                    "open_positions_count",
                    "daily_pnl",
                    "loss_streak",
                    "symbol_approval_rate",
                ],
            }
    except Exception as e:
        logger.error("Failed to fetch preference status", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/calibration/history")
async def get_calibration_history(limit: int = Query(50, ge=1, le=200)):
    """Get audit log of automatic and manual parameter calibration adjustments (TASK-4.3)."""
    try:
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
    except Exception as e:
        logger.error("Failed to fetch calibration history", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/calibration/run")
async def trigger_calibration(manual: bool = False):
    """Trigger dynamic self-calibration calculation and persist adjustments (TASK-4.3)."""
    try:
        from shared.feedback import FeedbackLoopService
        summary = FeedbackLoopService.get_summary(days=14)

        # Calculate adjustments
        adjustments = []
        with get_db() as db:
            # Check latest min_confidence log or default
            latest_conf_log = (
                db.query(CalibrationLog)
                .filter(CalibrationLog.parameter_name == "min_confidence")
                .order_by(CalibrationLog.created_at.desc())
                .first()
            )
            current_conf = latest_conf_log.new_value if latest_conf_log else 77.8

            decisive = summary.true_positives + summary.false_positives
            winrate = summary.trader_filtered_winrate if decisive > 0 else summary.algo_raw_winrate

            target_conf = current_conf
            conf_reason = "Winrate in neutral band (50-60%), min_confidence kept stable."

            if decisive >= 5:
                if winrate >= 60.0:
                    target_conf = max(70.0, current_conf - 2.0)
                    conf_reason = f"High winrate ({winrate}%), safely lowered threshold to capture more volume."
                elif winrate < 50.0:
                    target_conf = min(90.0, current_conf + 2.5)
                    conf_reason = f"Sub-50% winrate ({winrate}%), tightened threshold to filter weak setups."

            # Max 15% delta check
            max_delta = current_conf * 0.15
            delta = target_conf - current_conf
            clamped_delta = max(-max_delta, min(max_delta, delta))
            new_conf = round(current_conf + clamped_delta, 2)
            pct_change = round((clamped_delta / current_conf) * 100.0, 2) if current_conf != 0 else 0.0

            if abs(new_conf - current_conf) >= 0.1:
                log_entry = CalibrationLog(
                    parameter_name="min_confidence",
                    old_value=current_conf,
                    new_value=new_conf,
                    change_pct=pct_change,
                    reason=conf_reason,
                    auto_calibrated=not manual,
                    metrics_snapshot={
                        "winrate": winrate,
                        "decisive_signals": decisive,
                        "saved_capital_pct": summary.saved_capital_pct,
                    },
                )
                db.add(log_entry)
                adjustments.append({
                    "parameter": "min_confidence",
                    "old_value": current_conf,
                    "new_value": new_conf,
                    "change_pct": pct_change,
                    "reason": conf_reason,
                })

            db.commit()

        return {
            "status": "success",
            "adjustments_made": len(adjustments),
            "adjustments": adjustments,
            "metrics_evaluated": {
                "evaluated_signals": summary.total_evaluated,
                "algo_raw_winrate": summary.algo_raw_winrate,
                "saved_capital_pct": summary.saved_capital_pct,
                "missed_profit_pct": summary.missed_profit_pct,
            },
        }
    except Exception as e:
        logger.error("Failed to run calibration", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
