"""Signal-related events."""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import Field

from shared.events.base import BaseEvent


class SignalRawEvent(BaseEvent):
    """Emitted when raw signal is generated before LLM analysis."""

    event_type: Literal["signal.raw"] = "signal.raw"

    signal_id: int
    symbol: str
    direction: str  # long/short
    confidence: float

    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float

    # Context & Technicals
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    market_structure: Optional[dict[str, Any]] = None
    technical_score: Optional[float] = None
    indicators: Optional[dict[str, Any]] = None
    confluences: Optional[list[str]] = None

    # ML & Preference
    trader_approval_prob: Optional[float] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)


class SignalCreatedEvent(BaseEvent):
    """Emitted when a trading signal is ready (after LLM enrichment or bypass)."""

    event_type: Literal["signal.created"] = "signal.created"

    signal_id: int
    symbol: str
    direction: str  # long/short
    confidence: float

    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float

    # Context
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    market_structure: Optional[dict[str, Any]] = None
    technical_score: Optional[float] = None

    # ML & Preference
    trader_approval_prob: Optional[float] = None

    # LLM Analysis
    llm_grade: Optional[str] = None  # A, B, C
    llm_analysis: Optional[dict[str, Any]] = None
    llm_bypassed: bool = False

    # News
    news_sentiment: Optional[str] = None
    news_titles: Optional[list[str]] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)


class SignalApprovedEvent(BaseEvent):
    """Emitted when a signal is approved by user."""

    event_type: Literal["signal.approved"] = "signal.approved"

    signal_id: int
    approved_at: datetime = Field(default_factory=datetime.utcnow)
    approved_by: str = "telegram"  # telegram, auto, api
    telegram_user_id: Optional[int] = None
    telegram_username: Optional[str] = None
    reaction_time_seconds: Optional[int] = None


class SignalRejectedEvent(BaseEvent):
    """Emitted when a signal is rejected by user."""

    event_type: Literal["signal.rejected"] = "signal.rejected"

    signal_id: int
    rejected_at: datetime = Field(default_factory=datetime.utcnow)
    rejected_by: str = "telegram"
    telegram_user_id: Optional[int] = None
    telegram_username: Optional[str] = None
    reject_reason: Optional[str] = None
    reaction_time_seconds: Optional[int] = None


class SignalsResolvedEvent(BaseEvent):
    """Emitted when batch of signals is resolved."""

    event_type: Literal["signals.resolved"] = "signals.resolved"

    resolved_count: int
    tp_hit: int
    sl_hit: int
    neutral: int
    resolved_at: datetime = Field(default_factory=datetime.utcnow)


class TriggerResolveEvent(BaseEvent):
    """Internal trigger for signal tracker to run resolution."""

    event_type: Literal["trigger.resolve"] = "trigger.resolve"

    triggered_at: datetime = Field(default_factory=datetime.utcnow)


class TriggerScanEvent(BaseEvent):
    """Trigger signal generator to run a market scan immediately."""

    event_type: Literal["trigger.scan"] = "trigger.scan"

    triggered_by: str = "api"
    triggered_at: datetime = Field(default_factory=datetime.utcnow)


class ModeChangedEvent(BaseEvent):
    """Emitted when trading mode is changed manually or automatically."""
    event_type: Literal["mode.changed"] = "mode.changed"
    mode: str
    source: str
    override_until: Optional[datetime] = None
    changed_at: datetime = Field(default_factory=datetime.utcnow)


class MorningBriefingEvent(BaseEvent):
    """Emitted by signal-generator when morning briefing is ready."""
    event_type: Literal["morning.briefing"] = "morning.briefing"

    btc_price_open: float
    btc_price_close: float
    btc_change_pct: float
    top_movers: list
    funding_spikes: list
    total_long_liquidations: float
    total_short_liquidations: float
    structure_notes: list
    potential_setups: list
    generated_at: datetime = Field(default_factory=datetime.utcnow)
