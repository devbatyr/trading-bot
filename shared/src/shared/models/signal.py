"""Signal-related models."""

from __future__ import annotations

from datetime import datetime
from enum import Enum as PyEnum
from typing import TYPE_CHECKING, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.base import Base

if TYPE_CHECKING:
    from shared.models.outcome import SignalOutcome
    from shared.models.trade import ExecutedTrade
    from shared.models.trader_action import TraderAction


class SignalStatus(str, PyEnum):
    """Signal status enumeration."""
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class TradeDirection(str, PyEnum):
    """Trade direction enumeration."""
    LONG = "long"
    SHORT = "short"


class TradeSignal(Base):
    """Trade signal model."""
    __tablename__ = "trade_signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)  # long/short
    status: Mapped[str] = mapped_column(
        String(20), default=SignalStatus.PENDING.value, index=True
    )

    # Entry and exit levels
    entry_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    stop_loss: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    take_profit: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Risk metrics
    confidence_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 0-100
    risk_reward_ratio: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    risk_percent: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Analysis data
    technical_analysis: Mapped[Optional[dict]] = mapped_column(JSON, default=dict)
    ai_reasoning: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    indicators: Mapped[Optional[dict]] = mapped_column(JSON, default=dict)
    news_sentiment: Mapped[Optional[dict]] = mapped_column(JSON, default=dict)

    # Position sizing
    position_size: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    leverage: Mapped[int] = mapped_column(Integer, default=1)

    # Higher timeframe context
    higher_tf_trend: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True
    )  # aligned_1h, aligned_4h, mixed, conflict
    funding_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    funding_adjustment: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )  # how much funding changed confidence
    btc_correlation_at_signal: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True
    )  # bullish, bearish, neutral
    outcome_recorded: Mapped[bool] = mapped_column(Boolean, default=False)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    executed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rejected_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Decision audit & reaction
    reject_reason: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    reaction_time_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # News-filter features (typed probabilities or {"status": "unavailable"})
    news_features: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    # Selector decision audit
    selector_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    selector_rank: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    selector_model_version: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decision_source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # auto / manual_override

    # Text card (docs/training/dataset-contract.md) and the raw news it was built from
    card_schema_version: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    card_inputs: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    card_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    news_snapshot: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    signal_ts: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # boundary of the last closed 15m candle

    # Relations
    executed_trade_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("executed_trades.id"), nullable=True
    )
    executed_trade: Mapped[Optional["ExecutedTrade"]] = relationship(
        "ExecutedTrade",
        back_populates="signal",
        foreign_keys=[executed_trade_id],
    )
    market_context: Mapped[Optional["MarketContext"]] = relationship(
        "MarketContext",
        back_populates="signal",
        uselist=False,
    )
    outcome: Mapped[Optional["SignalOutcome"]] = relationship(
        "SignalOutcome",
        back_populates="signal",
        uselist=False,
    )
    actions: Mapped[list["TraderAction"]] = relationship(
        "TraderAction",
        back_populates="signal",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<TradeSignal(id={self.id}, symbol={self.symbol}, "
            f"direction={self.direction}, status={self.status})>"
        )


class MarketContext(Base):
    """Market context at the time of signal generation."""
    __tablename__ = "market_contexts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trade_signals.id"), nullable=False, unique=True
    )

    btc_1h_trend: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    btc_4h_trend: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    funding_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    funding_annualized: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # OI and Liquidation data
    open_interest: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oi_change_24h: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    long_liquidation_4h: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )  # USD value of long liquidations
    short_liquidation_4h: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )  # USD value of short liquidations

    # Market structure
    market_structure: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bos: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    choch: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)

    timestamp: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relations
    signal: Mapped[TradeSignal] = relationship(
        "TradeSignal",
        back_populates="market_context",
        foreign_keys=[signal_id],
    )

    def __repr__(self) -> str:
        return f"<MarketContext(signal_id={self.signal_id}, btc_1h={self.btc_1h_trend})>"




class SystemState(Base):
    """Persistent system state (mode, overrides)."""
    __tablename__ = "system_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    value: Mapped[Optional[dict]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    def __repr__(self) -> str:
        return f"<SystemState(key={self.key}, value={self.value})>"

class MarketDataCache(Base):
    """Cache for market data to reduce API calls."""
    __tablename__ = "market_data_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    cached_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # New columns for overnight analysis
    price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    volume_24h: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    funding_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    open_interest: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    long_liquidation_4h: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    short_liquidation_4h: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_overnight_snapshot: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    def __repr__(self) -> str:
        return f"<MarketDataCache(symbol={self.symbol}, timeframe={self.timeframe})>"