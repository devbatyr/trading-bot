"""Trade-related models."""

from __future__ import annotations

from datetime import datetime
from enum import Enum as PyEnum
from typing import TYPE_CHECKING, Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.base import Base

if TYPE_CHECKING:
    from shared.models.outcome import SignalOutcome
    from shared.models.signal import TradeSignal
    from shared.models.trader_action import TraderAction


class TradeStatus(str, PyEnum):
    """Trade status enumeration."""
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class ExecutedTrade(Base):
    """Executed trade model."""
    __tablename__ = "executed_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("trade_signals.id"), nullable=True
    )

    # Trade details
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default=TradeStatus.OPEN.value, index=True
    )

    # Entry order
    entry_order_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    entry_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    entry_quantity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    entry_filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Exit order
    exit_order_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    exit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    exit_quantity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    exit_filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Stop loss
    stop_loss_order_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    stop_loss_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    stop_loss_triggered: Mapped[bool] = mapped_column(Boolean, default=False)

    # Take profit
    take_profit_order_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    take_profit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    take_profit_triggered: Mapped[bool] = mapped_column(Boolean, default=False)

    # Smart Position Management (TASK-5.1)
    tp1_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    tp2_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    is_breakeven: Mapped[bool] = mapped_column(Boolean, default=False)
    trailing_stop_active: Mapped[bool] = mapped_column(Boolean, default=False)
    trailing_stop_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    highest_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lowest_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    remaining_quantity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    partial_pnl: Mapped[float] = mapped_column(Float, default=0.0)

    # Position details
    leverage: Mapped[int] = mapped_column(Integer, default=1)
    margin_used: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # P&L
    realized_pnl: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    realized_pnl_percent: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fees_paid: Mapped[float] = mapped_column(Float, default=0.0)

    # Outcome tracking
    outcome_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("signal_outcomes.id"), nullable=True
    )

    # Timestamps
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Manual closure and audit
    manually_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    close_reason: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    closed_by_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Relations
    signal: Mapped[Optional["TradeSignal"]] = relationship(
        "TradeSignal",
        back_populates="executed_trade",
        foreign_keys="TradeSignal.executed_trade_id",
    )
    outcome: Mapped[Optional["SignalOutcome"]] = relationship(
        "SignalOutcome",
        back_populates="executed_trade",
    )
    actions: Mapped[list["TraderAction"]] = relationship(
        "TraderAction",
        back_populates="trade",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<ExecutedTrade(id={self.id}, symbol={self.symbol}, "
            f"direction={self.direction}, status={self.status})>"
        )

    @property
    def is_open(self) -> bool:
        """Check if trade is still open."""
        return self.status == TradeStatus.OPEN.value

    @property
    def is_profitable(self) -> Optional[bool]:
        """Check if trade was profitable."""
        if self.realized_pnl is None:
            return None
        return self.realized_pnl > 0


class DailyPnL(Base):
    """Daily P&L tracking."""
    __tablename__ = "daily_pnl"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True, unique=True)

    # Trading metrics
    total_trades: Mapped[int] = mapped_column(Integer, default=0)
    winning_trades: Mapped[int] = mapped_column(Integer, default=0)
    losing_trades: Mapped[int] = mapped_column(Integer, default=0)

    # P&L
    gross_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    fees: Mapped[float] = mapped_column(Float, default=0.0)
    net_pnl: Mapped[float] = mapped_column(Float, default=0.0)

    # Balance
    starting_balance: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ending_balance: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Calculated metrics
    win_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    profit_factor: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_drawdown: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    def __repr__(self) -> str:
        return f"<DailyPnL(date={self.date.date()}, net_pnl={self.net_pnl})>"
