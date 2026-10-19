"""Signal-related events."""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import Field

from shared.events.base import BaseEvent


class SignalRawEvent(BaseEvent):
    """Emitted by signal-generator for every candidate that passed the scanner."""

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
    open_interest: Optional[float] = None
    market_structure: Optional[dict[str, Any]] = None
    technical_score: Optional[float] = None
    indicators: Optional[dict[str, Any]] = None
    confluences: Optional[list[str]] = None

    # Candidates of one scanner run share scan_id (selector batches by it)
    scan_id: Optional[str] = None

    # Boundary of the last closed 15m candle the analysis ran on, and the card snapshot (shared.cards.card_v1.CardInputs)
    signal_ts: Optional[datetime] = None
    card_inputs: Optional[dict[str, Any]] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)


class SignalScoredEvent(BaseEvent):
    """Emitted by news-filter: candidate enriched with news features."""

    event_type: Literal["signal.scored"] = "signal.scored"

    signal_id: int
    symbol: str
    direction: str  # long/short
    confidence: float

    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float

    # Context & Technicals (passed through from signal.raw)
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    market_structure: Optional[dict[str, Any]] = None
    technical_score: Optional[float] = None
    indicators: Optional[dict[str, Any]] = None
    confluences: Optional[list[str]] = None

    # News features: typed probabilities, or {"status": "unavailable"}
    news_features: Optional[dict[str, Any]] = None
    news_bypassed: bool = False
    # p(adverse_event) >= NEWS_ADVERSE_BLOCK_THRESHOLD: selector must not pass the signal on
    news_block: bool = False

    # collect mode: the text card was built and stored on the TradeSignal row
    card_schema_version: Optional[str] = None

    scan_id: Optional[str] = None
    signal_ts: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class SignalSelectedEvent(BaseEvent):
    """Emitted by selector: candidate chosen for execution."""

    event_type: Literal["signal.selected"] = "signal.selected"

    signal_id: int
    symbol: str
    direction: str  # long/short

    scan_id: Optional[str] = None
    selector_score: Optional[float] = None
    selector_rank: Optional[int] = None
    selector_model_version: Optional[str] = None
    size_factor: float = 1.0
    decision_source: str = "auto"  # auto / manual_override (api-gateway emergency path)

    news_features: Optional[dict[str, Any]] = None
    news_bypassed: bool = False

    selected_at: datetime = Field(default_factory=datetime.utcnow)


class SignalRejectedEvent(BaseEvent):
    """Emitted when a signal is rejected (selector, risk manager or manual override)."""

    event_type: Literal["signal.rejected"] = "signal.rejected"

    signal_id: int
    rejected_at: datetime = Field(default_factory=datetime.utcnow)
    rejected_by: str = "selector"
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
