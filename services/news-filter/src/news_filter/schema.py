"""Typed questions asked to the decision model (ROADMAP phase 1) and derivation of ``news_features``.

Every answer is a probability distribution over a closed set of options (never free text). The set of
questions is versioned: bump SCHEMA_VERSION on ANY change to ids, types, option lists or question wording,
so cached answers and stored ``news_features`` can be told apart. Thresholds are NOT part of the schema.
"""

from dataclasses import dataclass
from typing import Any, Literal, Optional

SCHEMA_VERSION = 1

QuestionType = Literal["noul", "choice", "score"]


@dataclass(frozen=True)
class Question:
    id: str
    type: QuestionType
    text: str
    options: tuple[str, ...]
    fallback: str  # option used when the model returns nothing usable for this question


EVENT_TYPES = ("hack", "delisting", "regulatory", "exploit", "listing", "partnership", "upgrade", "macro", "noise", "none")
ADVERSE_EVENT_TYPES = ("hack", "delisting", "regulatory", "exploit")

ADVERSE_EVENT = Question(
    id="adverse_event",
    type="noul",
    text=(
        "Is there a materially negative event for this asset in the last 24 hours "
        "(hack, delisting, lawsuit, withdrawal halt, team doxxing)?"
    ),
    options=("yes", "no"),
    fallback="no",
)
EVENT_TYPE = Question(
    id="event_type",
    type="choice",
    text="Which type of event dominates the news for this asset in the last 24 hours?",
    options=EVENT_TYPES,
    fallback="none",
)
DIRECTION_BIAS = Question(
    id="direction_bias",
    type="choice",
    text="Where does the news background push this asset over the next 4 hours?",
    options=("bullish", "bearish", "neutral"),
    fallback="neutral",
)
DIRECTION_CONFLICT = Question(
    id="direction_conflict",
    type="noul",
    text="Does the news background contradict the direction of the trade (LONG/SHORT given in the state)?",
    options=("yes", "no"),
    fallback="no",
)
MARKET_REGIME = Question(
    id="market_regime",
    type="choice",
    text="What is the overall market regime given BTC/macro news and the Fear & Greed index?",
    options=("risk_on", "risk_off", "neutral"),
    fallback="neutral",
)
NEWS_RELEVANCE = Question(
    id="news_relevance",
    type="score",
    text="How relevant is the provided news to this specific asset (1 = not at all, 5 = entirely)?",
    options=("1", "2", "3", "4", "5"),
    fallback="1",
)

QUESTIONS: dict[str, Question] = {
    q.id: q
    for q in (ADVERSE_EVENT, EVENT_TYPE, DIRECTION_BIAS, DIRECTION_CONFLICT, MARKET_REGIME, NEWS_RELEVANCE)
}
SYMBOL_QUESTIONS: tuple[Question, ...] = (ADVERSE_EVENT, EVENT_TYPE, DIRECTION_BIAS, DIRECTION_CONFLICT, NEWS_RELEVANCE)
REGIME_QUESTIONS: tuple[Question, ...] = (MARKET_REGIME,)

Probs = dict[str, float]


class SchemaError(ValueError):
    """The model's answer does not fit the schema in a way that cannot be repaired."""


def normalize(question: Question, raw: Any) -> Optional[Probs]:
    """Closed-set, non-negative, sums to 1. Unknown options are dropped. None if nothing usable."""
    if not isinstance(raw, dict):
        return None
    probs: Probs = {}
    for option in question.options:
        try:
            value = float(raw.get(option, 0.0))
        except (TypeError, ValueError):
            continue
        if value > 0.0 and value == value:  # drops negatives and NaN
            probs[option] = value
    total = sum(probs.values())
    if total <= 0.0:
        return None
    return {o: probs.get(o, 0.0) / total for o in question.options}


def top(probs: Probs) -> tuple[str, float]:
    option = max(probs, key=probs.get)
    return option, probs[option]


def expected_score(probs: Probs) -> float:
    return sum(float(o) * p for o, p in probs.items())


def derive_symbol_features(
    answers: dict[str, Any],
    direction: str,
) -> dict[str, Any]:
    """Per-symbol part of news_features from raw model answers.

    adverse_event is mandatory (it drives the hard block): without a usable answer SchemaError is raised and the
    caller falls back to "unavailable". Other questions fall back to their fallback option and are reported in
    ``fallbacks_used``.
    """
    fallbacks: list[str] = []
    out: dict[str, Any] = {}

    adverse = normalize(ADVERSE_EVENT, answers.get(ADVERSE_EVENT.id))
    if adverse is None:
        raise SchemaError("no usable answer for adverse_event")
    out["adverse_event_p"] = adverse["yes"]

    for question in (EVENT_TYPE, DIRECTION_BIAS):
        probs = normalize(question, answers.get(question.id))
        if probs is None:
            fallbacks.append(question.id)
            probs = {o: (1.0 if o == question.fallback else 0.0) for o in question.options}
        option, p = top(probs)
        out[question.id] = {"top": option, "p": round(p, 4), "probs": {k: round(v, 4) for k, v in probs.items()}}

    conflict = normalize(DIRECTION_CONFLICT, answers.get(DIRECTION_CONFLICT.id))
    if conflict is None:
        fallbacks.append(DIRECTION_CONFLICT.id)
        conflict = {"yes": 0.0, "no": 1.0}
    out["direction_conflict_p"] = conflict["yes"]

    relevance = normalize(NEWS_RELEVANCE, answers.get(NEWS_RELEVANCE.id))
    if relevance is None:
        fallbacks.append(NEWS_RELEVANCE.id)
        relevance = {o: (1.0 if o == NEWS_RELEVANCE.fallback else 0.0) for o in NEWS_RELEVANCE.options}
    out["news_relevance"] = {
        "expected": round(expected_score(relevance), 4),
        "probs": {k: round(v, 4) for k, v in relevance.items()},
    }

    out["fallbacks_used"] = fallbacks
    out["warnings"] = consistency_warnings(out, direction)
    return out


def derive_regime(answer: Any) -> Optional[dict[str, Any]]:
    probs = normalize(MARKET_REGIME, answer)
    if probs is None:
        return None
    option, p = top(probs)
    return {"top": option, "p": round(p, 4), "probs": {k: round(v, 4) for k, v in probs.items()}}


def consistency_warnings(features: dict[str, Any], direction: str) -> list[str]:
    """Cross-checks between independently answered questions. They only annotate, they never change numbers."""
    warnings: list[str] = []
    adverse_p = features["adverse_event_p"]
    event = features["event_type"]["top"]
    bias = features["direction_bias"]["top"]
    conflict_p = features["direction_conflict_p"]

    if adverse_p >= 0.5 and event in ("none", "noise"):
        warnings.append("adverse_event_without_event_type")
    if adverse_p < 0.2 and event in ADVERSE_EVENT_TYPES:
        warnings.append("adverse_event_type_without_adverse_event")
    if features["news_relevance"]["expected"] <= 1.5 and adverse_p >= 0.5:
        warnings.append("adverse_event_on_irrelevant_news")

    implied = None
    if bias == "bullish":
        implied = direction == "short"
    elif bias == "bearish":
        implied = direction == "long"
    if implied is True and conflict_p < 0.2:
        warnings.append("bias_conflicts_with_trade_but_conflict_low")
    if implied is False and conflict_p >= 0.8:
        warnings.append("conflict_high_but_bias_aligned")
    if bias == "neutral" and conflict_p >= 0.8:
        warnings.append("conflict_high_but_bias_neutral")
    return warnings
