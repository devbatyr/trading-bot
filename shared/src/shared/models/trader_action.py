"""Trader action audit trail model."""

from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.base import Base

if TYPE_CHECKING:
    from shared.models.signal import TradeSignal
    from shared.models.trade import ExecutedTrade


class TraderAction(Base):
    """Audit trail record for trader decisions and lifecycle actions."""
    __tablename__ = "trader_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("trade_signals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    trade_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("executed_trades.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Actor identity
    telegram_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True, index=True
    )
    telegram_username: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )

    # Action details
    action_type: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True
    )  # signal_approved, signal_rejected, position_closed_manual, sl_adjusted, etc.
    reaction_time_seconds: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )  # Elapsed seconds from signal generation to trader click

    # Reasons & Comments
    reject_reason: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )  # weak_setup, bad_rr, wrong_direction, news, already_in_position, intuition, etc.
    close_reason: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )  # manual_profit, cut_risk, news, adverse_move, quick_close, etc.
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Market snapshot at the exact moment of user action
    market_snapshot: Mapped[Optional[dict]] = mapped_column(
        JSONB, default=dict, nullable=True
    )
    pnl_at_action: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Timestamp
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False, index=True
    )

    # Relationships
    signal: Mapped[Optional["TradeSignal"]] = relationship(
        "TradeSignal", back_populates="actions", foreign_keys=[signal_id]
    )
    trade: Mapped[Optional["ExecutedTrade"]] = relationship(
        "ExecutedTrade", back_populates="actions", foreign_keys=[trade_id]
    )

    def __repr__(self) -> str:
        return (
            f"<TraderAction(id={self.id}, action={self.action_type}, "
            f"signal_id={self.signal_id}, trade_id={self.trade_id})>"
        )
