"""Re-export feedback service from shared (TASK-4.2)."""

from shared.feedback import (
    QUADRANT_CORRECT_REJECTION,
    QUADRANT_FALSE_POSITIVE,
    QUADRANT_MISSED_OPPORTUNITY,
    QUADRANT_NEUTRAL,
    QUADRANT_NOT_DECIDED,
    QUADRANT_TRUE_POSITIVE,
    DecisionMatrixSummary,
    FeedbackLoopService,
    determine_decision_quadrant,
)

__all__ = [
    "FeedbackLoopService",
    "determine_decision_quadrant",
    "DecisionMatrixSummary",
    "QUADRANT_TRUE_POSITIVE",
    "QUADRANT_FALSE_POSITIVE",
    "QUADRANT_MISSED_OPPORTUNITY",
    "QUADRANT_CORRECT_REJECTION",
    "QUADRANT_NEUTRAL",
    "QUADRANT_NOT_DECIDED",
]
