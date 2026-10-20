"""Outcome-related models."""

from __future__ import annotations

from datetime import datetime
from enum import Enum as PyEnum
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.base import Base

if TYPE_CHECKING:
    from shared.models.signal import TradeSignal
    from shared.models.trade import ExecutedTrade


class SignalOutcomeStatus(str, PyEnum):
    """Signal outcome enumeration."""
    PENDING = "pending"
    TP_HIT = "tp_hit"
    SL_HIT = "sl_hit"
    NEUTRAL = "neutral"


class SignalOutcome(Base):
    """Outcome tracking for all signals (executed, rejected, expired)."""
    __tablename__ = "signal_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trade_signals.id"), nullable=False, unique=True
    )

    outcome: Mapped[str] = mapped_column(
        String(20), default=SignalOutcomeStatus.PENDING.value
    )
    max_profit_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_loss_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    final_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    window_hours: Mapped[int] = mapped_column(Integer, default=4)

    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    decision_quadrant: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, index=True)

    # Label (shared.labeling.OutcomeLabel); r_multiple excludes fees, fees_r is separate
    r_multiple: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mfe_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mae_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    bars_to_outcome: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    horizon_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    ambiguous_bar: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    fees_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Contract 1.2 label fields (NULL = labelled before migration 008, such rows are not exported)
    reach_1r: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    taker_fills: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    maker_fills: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    taker_notional_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    maker_notional_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Relations
    signal: Mapped[TradeSignal] = relationship(
        "TradeSignal",
        back_populates="outcome",
        foreign_keys=[signal_id],
    )
    executed_trade: Mapped[Optional["ExecutedTrade"]] = relationship(
        "ExecutedTrade",
        back_populates="outcome",
    )

    def __repr__(self) -> str:
        return f"<SignalOutcome(signal_id={self.signal_id}, outcome={self.outcome})>"
