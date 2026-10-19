"""Shared outcome-based feedback loop and decision matrix evaluation (TASK-4.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from shared.database import get_db
from shared.logger import get_logger
from shared.models import (
    SignalOutcome,
    SignalOutcomeStatus,
    SignalStatus,
    TradeSignal,
    TraderAction,
)

logger = get_logger(__name__)

QUADRANT_TRUE_POSITIVE = "true_positive"
QUADRANT_FALSE_POSITIVE = "false_positive"
QUADRANT_MISSED_OPPORTUNITY = "missed_opportunity"
QUADRANT_CORRECT_REJECTION = "correct_rejection"
QUADRANT_NEUTRAL = "neutral"
QUADRANT_NOT_DECIDED = "not_decided"  # rejected/expired for a reason other than a selector decision

# Only a rejection made by the selector is a "decision" for missed_opportunity / correct_rejection. Other
# refusals (paused, news_block, risk manager, execution_error, manual override, expiry) are not.
SELECTOR_REJECT_PREFIX = "selector"


@dataclass
class DecisionMatrixSummary:
    """Summary of the 4-quadrant decision matrix."""
    true_positives: int = 0
    false_positives: int = 0
    missed_opportunities: int = 0
    correct_rejections: int = 0
    neutral_count: int = 0
    not_decided_count: int = 0
    total_evaluated: int = 0

    saved_capital_pct: float = 0.0
    missed_profit_pct: float = 0.0
    net_decision_alpha_pct: float = 0.0

    algo_raw_winrate: float = 0.0
    trader_filtered_winrate: float = 0.0
    filter_precision: float = 0.0

    reason_breakdown: dict[str, dict[str, Any]] = field(default_factory=dict)
    symbol_breakdown: dict[str, dict[str, Any]] = field(default_factory=dict)


def determine_decision_quadrant(
    signal_status: str,
    outcome: str,
    has_approval: bool = False,
    has_rejection: bool = False,
    reject_reason: Optional[str] = None,
) -> str:
    """Determine decision quadrant.

    ``has_rejection`` (a legacy TraderAction row) no longer counts as a decision. A REJECTED signal is a decided
    rejection only when ``reject_reason`` starts with "selector"; EXPIRED and every other refusal are not_decided.
    """
    if outcome == SignalOutcomeStatus.NEUTRAL.value:
        return QUADRANT_NEUTRAL

    # Without a human in the loop there are no TraderAction rows: auto-selected signals are
    # recognised by their status (APPROVED = selected, EXECUTED = opened).
    is_approved = has_approval or signal_status in (
        SignalStatus.APPROVED.value,
        SignalStatus.EXECUTED.value,
    )
    is_rejected = signal_status == SignalStatus.REJECTED.value and (reject_reason or "").lower().startswith(SELECTOR_REJECT_PREFIX)
    refused_elsewhere = not is_approved and not is_rejected and (
        signal_status in (SignalStatus.REJECTED.value, SignalStatus.EXPIRED.value)
    )

    if is_approved:
        if outcome == SignalOutcomeStatus.TP_HIT.value:
            return QUADRANT_TRUE_POSITIVE
        elif outcome == SignalOutcomeStatus.SL_HIT.value:
            return QUADRANT_FALSE_POSITIVE

    if is_rejected:
        if outcome == SignalOutcomeStatus.TP_HIT.value:
            return QUADRANT_MISSED_OPPORTUNITY
        elif outcome == SignalOutcomeStatus.SL_HIT.value:
            return QUADRANT_CORRECT_REJECTION

    if refused_elsewhere:
        return QUADRANT_NOT_DECIDED
    return QUADRANT_NEUTRAL


class FeedbackLoopService:
    """Evaluates decision quality, saved capital, and missed profits across services."""

    @staticmethod
    def classify_outcome_quadrant(
        db,
        signal_id: int,
        outcome: str,
        signal_status: Optional[str] = None,
    ) -> str:
        """Classify a signal outcome based on database state."""
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
        status = signal_status or (signal.status if signal else SignalStatus.EXPIRED.value)

        actions = (
            db.query(TraderAction.action_type)
            .filter(TraderAction.signal_id == signal_id)
            .all()
        )
        action_types = {a[0] for a in actions}

        has_approval = "signal_approved" in action_types
        has_rejection = "signal_rejected" in action_types

        return determine_decision_quadrant(
            signal_status=status,
            outcome=outcome,
            has_approval=has_approval,
            has_rejection=has_rejection,
            reject_reason=signal.reject_reason if signal else None,
        )

    @classmethod
    def backfill_all_quadrants(cls) -> int:
        """Backfill historical records that have NULL decision_quadrant."""
        updated = 0
        with get_db() as db:
            outcomes = (
                db.query(SignalOutcome, TradeSignal)
                .join(TradeSignal, SignalOutcome.signal_id == TradeSignal.id)
                .filter(SignalOutcome.decision_quadrant == None)  # noqa: E711
                .all()
            )

            for outcome, signal in outcomes:
                action = (
                    db.query(TraderAction.action_type)
                    .filter(TraderAction.signal_id == signal.id)
                    .first()
                )
                has_app = action and action[0] == "signal_approved"
                has_rej = action and action[0] == "signal_rejected"

                quad = determine_decision_quadrant(
                    signal_status=signal.status,
                    outcome=outcome.outcome,
                    has_approval=has_app,
                    has_rejection=has_rej,
                    reject_reason=signal.reject_reason,
                )
                outcome.decision_quadrant = quad
                updated += 1

            if updated > 0:
                db.commit()
                logger.info("Backfilled historical decision quadrants", count=updated)

        return updated

    @classmethod
    def get_summary(cls, days: Optional[int] = None) -> DecisionMatrixSummary:
        """Calculate complete 4-quadrant summary and financial impact metrics."""
        summary = DecisionMatrixSummary()

        with get_db() as db:
            query = (
                db.query(SignalOutcome, TradeSignal)
                .join(TradeSignal, SignalOutcome.signal_id == TradeSignal.id)
            )

            if days is not None and days > 0:
                since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
                query = query.filter(SignalOutcome.resolved_at >= since)

            results = query.all()

            actions_by_sig: dict[int, TraderAction] = {}
            signal_ids = [s.id for _, s in results]
            if signal_ids:
                acts = (
                    db.query(TraderAction)
                    .filter(TraderAction.signal_id.in_(signal_ids))
                    .all()
                )
                for a in acts:
                    if a.signal_id:
                        actions_by_sig[a.signal_id] = a

            tp_cnt = 0
            fp_cnt = 0
            missed_cnt = 0
            rej_cnt = 0
            neutral_cnt = 0
            not_decided_cnt = 0

            saved_cap = 0.0
            missed_prof = 0.0

            reason_stats: dict[str, dict[str, Any]] = {}
            symbol_stats: dict[str, dict[str, Any]] = {}

            for outcome, signal in results:
                quad = outcome.decision_quadrant
                if not quad:
                    act = actions_by_sig.get(signal.id)
                    has_app = act and act.action_type == "signal_approved"
                    has_rej = act and act.action_type == "signal_rejected"
                    quad = determine_decision_quadrant(
                        signal_status=signal.status,
                        outcome=outcome.outcome,
                        has_approval=has_app,
                        has_rejection=has_rej,
                        reject_reason=signal.reject_reason,
                    )

                sym = signal.symbol
                if sym not in symbol_stats:
                    symbol_stats[sym] = {"tp": 0, "fp": 0, "missed": 0, "correct_rej": 0, "total": 0}
                symbol_stats[sym]["total"] += 1

                act = actions_by_sig.get(signal.id)
                reason = act.reject_reason if act and act.reject_reason else "none"

                if quad == QUADRANT_TRUE_POSITIVE:
                    tp_cnt += 1
                    symbol_stats[sym]["tp"] += 1
                elif quad == QUADRANT_FALSE_POSITIVE:
                    fp_cnt += 1
                    symbol_stats[sym]["fp"] += 1
                elif quad == QUADRANT_MISSED_OPPORTUNITY:
                    missed_cnt += 1
                    symbol_stats[sym]["missed"] += 1
                    profit = float(outcome.max_profit_pct or 0.0)
                    missed_prof += profit

                    if reason not in reason_stats:
                        reason_stats[reason] = {"missed": 0, "saved": 0, "missed_pct": 0.0, "saved_pct": 0.0}
                    reason_stats[reason]["missed"] += 1
                    reason_stats[reason]["missed_pct"] += profit

                elif quad == QUADRANT_CORRECT_REJECTION:
                    rej_cnt += 1
                    symbol_stats[sym]["correct_rej"] += 1
                    loss = abs(float(outcome.max_loss_pct or 0.0))
                    saved_cap += loss

                    if reason not in reason_stats:
                        reason_stats[reason] = {"missed": 0, "saved": 0, "missed_pct": 0.0, "saved_pct": 0.0}
                    reason_stats[reason]["saved"] += 1
                    reason_stats[reason]["saved_pct"] += loss
                elif quad == QUADRANT_NOT_DECIDED:
                    not_decided_cnt += 1
                else:
                    neutral_cnt += 1

            total_evaluated = tp_cnt + fp_cnt + missed_cnt + rej_cnt + neutral_cnt + not_decided_cnt
            approved_total = tp_cnt + fp_cnt
            algo_winners = tp_cnt + missed_cnt
            algo_decisive = tp_cnt + fp_cnt + missed_cnt + rej_cnt

            summary.true_positives = tp_cnt
            summary.false_positives = fp_cnt
            summary.missed_opportunities = missed_cnt
            summary.correct_rejections = rej_cnt
            summary.neutral_count = neutral_cnt
            summary.not_decided_count = not_decided_cnt
            summary.total_evaluated = total_evaluated

            summary.saved_capital_pct = round(saved_cap, 2)
            summary.missed_profit_pct = round(missed_prof, 2)
            summary.net_decision_alpha_pct = round(saved_cap - missed_prof, 2)

            summary.algo_raw_winrate = (
                round((algo_winners / algo_decisive) * 100, 1) if algo_decisive > 0 else 0.0
            )
            summary.trader_filtered_winrate = (
                round((tp_cnt / approved_total) * 100, 1) if approved_total > 0 else 0.0
            )
            rejections_total = rej_cnt + missed_cnt
            summary.filter_precision = (
                round((rej_cnt / rejections_total) * 100, 1) if rejections_total > 0 else 0.0
            )

            summary.reason_breakdown = reason_stats
            summary.symbol_breakdown = symbol_stats

        return summary
