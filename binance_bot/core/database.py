"""Database configuration and session management."""

from contextlib import contextmanager
from datetime import datetime
from enum import Enum as PyEnum
from typing import Generator, List, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker

from binance_bot.core.config import get_config
from binance_bot.core.logger import logger


class Base(DeclarativeBase):
    """Base class for all models."""
    pass


class SignalStatus(str, PyEnum):
    """Signal status enumeration."""
    PENDING = "pending"      # Waiting for approval
    APPROVED = "approved"    # Approved, ready to execute
    REJECTED = "rejected"    # Rejected by user
    EXECUTED = "executed"    # Order placed
    EXPIRED = "expired"      # Signal expired
    CANCELLED = "cancelled"  # Cancelled


class TradeDirection(str, PyEnum):
    """Trade direction enumeration."""
    LONG = "long"
    SHORT = "short"


class TradeStatus(str, PyEnum):
    """Trade status enumeration."""
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class SignalOutcomeStatus(str, PyEnum):
    """Signal outcome enumeration."""
    PENDING = "pending"
    TP_HIT = "tp_hit"
    SL_HIT = "sl_hit"
    NEUTRAL = "neutral"


class TradeSignal(Base):
    """Trade signal model."""
    __tablename__ = "trade_signals"

    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), nullable=False, index=True)
    direction = Column(String(10), nullable=False)  # long/short
    status = Column(String(20), default=SignalStatus.PENDING, index=True)

    # Entry and exit levels
    entry_price = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    take_profit = Column(Float, nullable=True)

    # Risk metrics
    confidence_score = Column(Float, nullable=True)  # 0-100
    risk_reward_ratio = Column(Float, nullable=True)
    risk_percent = Column(Float, nullable=True)

    # Analysis data
    technical_analysis = Column(JSON, default=dict)
    ai_reasoning = Column(Text, nullable=True)
    indicators = Column(JSON, default=dict)
    news_sentiment = Column(JSON, default=dict)

    # Position sizing
    position_size = Column(Float, nullable=True)
    leverage = Column(Integer, default=1)

    # Higher timeframe context
    higher_tf_trend = Column(String(20), nullable=True)  # aligned_1h, aligned_4h, mixed, conflict
    funding_rate = Column(Float, nullable=True)
    funding_adjustment = Column(Float, nullable=True)  # how much funding changed confidence
    btc_correlation_at_signal = Column(String(20), nullable=True)  # bullish, bearish, neutral
    outcome_recorded = Column(Boolean, default=False)

    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    executed_at = Column(DateTime, nullable=True)

    # Relations
    executed_trade_id = Column(Integer, ForeignKey("executed_trades.id"), nullable=True)
    executed_trade = relationship("ExecutedTrade", back_populates="signal", foreign_keys=[executed_trade_id])
    market_context = relationship("MarketContext", back_populates="signal", uselist=False)
    outcome = relationship("SignalOutcome", back_populates="signal", uselist=False)

    def __repr__(self) -> str:
        return f"<TradeSignal(id={self.id}, symbol={self.symbol}, direction={self.direction}, status={self.status})>"


class ExecutedTrade(Base):
    """Executed trade model."""
    __tablename__ = "executed_trades"

    id = Column(Integer, primary_key=True)
    signal_id = Column(Integer, ForeignKey("trade_signals.id"), nullable=True)

    # Trade details
    symbol = Column(String(20), nullable=False, index=True)
    direction = Column(String(10), nullable=False)
    status = Column(String(20), default=TradeStatus.OPEN, index=True)

    # Entry order
    entry_order_id = Column(String(100), nullable=True)
    entry_price = Column(Float, nullable=True)
    entry_quantity = Column(Float, nullable=True)
    entry_filled_at = Column(DateTime, nullable=True)

    # Exit order
    exit_order_id = Column(String(100), nullable=True)
    exit_price = Column(Float, nullable=True)
    exit_quantity = Column(Float, nullable=True)
    exit_filled_at = Column(DateTime, nullable=True)

    # Stop loss
    stop_loss_order_id = Column(String(100), nullable=True)
    stop_loss_price = Column(Float, nullable=True)
    stop_loss_triggered = Column(Boolean, default=False)

    # Take profit
    take_profit_order_id = Column(String(100), nullable=True)
    take_profit_price = Column(Float, nullable=True)
    take_profit_triggered = Column(Boolean, default=False)

    # Position details
    leverage = Column(Integer, default=1)
    margin_used = Column(Float, nullable=True)

    # P&L
    realized_pnl = Column(Float, nullable=True)
    realized_pnl_percent = Column(Float, nullable=True)
    fees_paid = Column(Float, default=0.0)

    # Outcome tracking
    outcome_id = Column(Integer, ForeignKey("signal_outcomes.id"), nullable=True)

    # Timestamps
    opened_at = Column(DateTime, default=datetime.utcnow)
    closed_at = Column(DateTime, nullable=True)

    # Relations
    signal = relationship("TradeSignal", back_populates="executed_trade", foreign_keys=[TradeSignal.executed_trade_id])
    outcome = relationship("SignalOutcome", back_populates="executed_trade")

    def __repr__(self) -> str:
        return f"<ExecutedTrade(id={self.id}, symbol={self.symbol}, direction={self.direction}, status={self.status})>"

    @property
    def is_open(self) -> bool:
        """Check if trade is still open."""
        return self.status == TradeStatus.OPEN

    @property
    def is_profitable(self) -> Optional[bool]:
        """Check if trade was profitable."""
        if self.realized_pnl is None:
            return None
        return self.realized_pnl > 0


class DailyPnL(Base):
    """Daily P&L tracking."""
    __tablename__ = "daily_pnl"

    id = Column(Integer, primary_key=True)
    date = Column(DateTime, nullable=False, index=True, unique=True)

    # Trading metrics
    total_trades = Column(Integer, default=0)
    winning_trades = Column(Integer, default=0)
    losing_trades = Column(Integer, default=0)

    # P&L
    gross_pnl = Column(Float, default=0.0)
    fees = Column(Float, default=0.0)
    net_pnl = Column(Float, default=0.0)

    # Balance
    starting_balance = Column(Float, nullable=True)
    ending_balance = Column(Float, nullable=True)

    # Calculated metrics
    win_rate = Column(Float, nullable=True)
    profit_factor = Column(Float, nullable=True)
    max_drawdown = Column(Float, nullable=True)

    def __repr__(self) -> str:
        return f"<DailyPnL(date={self.date.date()}, net_pnl={self.net_pnl})>"


class SignalOutcome(Base):
    """Outcome tracking for all signals (executed, rejected, expired)."""
    __tablename__ = "signal_outcomes"

    id = Column(Integer, primary_key=True)
    signal_id = Column(Integer, ForeignKey("trade_signals.id"), nullable=False, unique=True)

    outcome = Column(String(20), default=SignalOutcomeStatus.PENDING)
    max_profit_pct = Column(Float, nullable=True)
    max_loss_pct = Column(Float, nullable=True)
    final_price = Column(Float, nullable=True)
    window_hours = Column(Integer, default=4)

    resolved_at = Column(DateTime, nullable=True)

    # Relations
    signal = relationship("TradeSignal", back_populates="outcome", foreign_keys=[signal_id])
    executed_trade = relationship("ExecutedTrade", back_populates="outcome")

    def __repr__(self) -> str:
        return f"<SignalOutcome(signal_id={self.signal_id}, outcome={self.outcome})>"


class MarketContext(Base):
    """Market context at the time of signal generation."""
    __tablename__ = "market_contexts"

    id = Column(Integer, primary_key=True)
    signal_id = Column(Integer, ForeignKey("trade_signals.id"), nullable=False, unique=True)

    btc_1h_trend = Column(String(20), nullable=True)
    btc_4h_trend = Column(String(20), nullable=True)
    funding_rate = Column(Float, nullable=True)
    funding_annualized = Column(Float, nullable=True)

    # OI and Liquidation data
    open_interest = Column(Float, nullable=True)
    oi_change_24h = Column(Float, nullable=True)
    long_liquidation_4h = Column(Float, nullable=True)  # USD value of long liquidations
    short_liquidation_4h = Column(Float, nullable=True)  # USD value of short liquidations

    timestamp = Column(DateTime, default=datetime.utcnow)

    # Relations
    signal = relationship("TradeSignal", back_populates="market_context", foreign_keys=[signal_id])

    def __repr__(self) -> str:
        return f"<MarketContext(signal_id={self.signal_id}, btc_1h={self.btc_1h_trend})>"


class MarketDataCache(Base):
    """Cache for market data to reduce API calls."""
    __tablename__ = "market_data_cache"

    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), nullable=False, index=True)
    timeframe = Column(String(10), nullable=False)
    data = Column(JSON, nullable=False)
    cached_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        # Unique constraint to prevent duplicates
        {"sqlite_autoincrement": True},
    )


class UserSettings(Base):
    """User preferences and settings."""
    __tablename__ = "user_settings"

    id = Column(Integer, primary_key=True)

    # Trading settings
    risk_per_trade = Column(Float, default=0.02)
    max_positions = Column(Integer, default=5)
    leverage = Column(Integer, default=3)

    # Auto-approve threshold (0.0 = disabled, 0.85 = high confidence)
    auto_approve_threshold = Column(Float, default=0.0)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self) -> str:
        return f"<UserSettings(id={self.id})>"


# Database engine and session
_engine = None
_SessionLocal = None


def get_engine():
    """Get or create database engine."""
    global _engine
    if _engine is None:
        config = get_config()
        _engine = create_engine(
            config.database_url,
            echo=False,
            connect_args={"check_same_thread": False, "timeout": 30} if "sqlite" in config.database_url else {},
        )
    return _engine


def get_sessionmaker():
    """Get or create session maker."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,  # объекты остаются читаемыми после закрытия сессии
            bind=get_engine(),
        )
    return _SessionLocal


@contextmanager
def get_db() -> Generator:
    """Get database session context manager."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception as e:
        session.rollback()
        logger.error("Database error", error=str(e))
        raise
    finally:
        session.close()


def init_db() -> None:
    """Initialize database - create all tables."""
    logger.info("Initializing database...")
    Base.metadata.create_all(bind=get_engine())
    logger.info("Database initialized successfully")


def get_pending_signals(db) -> List[TradeSignal]:
    """Get all pending signals."""
    return db.query(TradeSignal).filter(TradeSignal.status == SignalStatus.PENDING).all()


def get_open_positions(db) -> List[ExecutedTrade]:
    """Get all open positions."""
    return db.query(ExecutedTrade).filter(ExecutedTrade.status == TradeStatus.OPEN).all()


def get_signal_by_id(db, signal_id: int) -> Optional[TradeSignal]:
    """Get signal by ID."""
    return db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()


def get_trade_history(db, limit: int = 100) -> List[ExecutedTrade]:
    """Get trade history ordered by date."""
    return (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED)
        .order_by(ExecutedTrade.closed_at.desc())
        .limit(limit)
        .all()
    )