"""Database configuration and session management."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from shared.config import get_config
from shared.logger import get_logger
from shared.models.base import Base

logger = get_logger(__name__)

# Global engine and session maker
_engine: Optional[object] = None
_SessionLocal: Optional[sessionmaker] = None


def get_engine() -> object:
    """Get or create database engine."""
    global _engine
    if _engine is None:
        config = get_config()
        connect_args = {}

        db_url = config.database_url
        if db_url.startswith("postgresql://"):
            db_url = db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

        # SQLite specific args
        if "sqlite" in db_url:
            connect_args = {
                "check_same_thread": False,
                "timeout": 30,
            }

        # Postgres: session in UTC so comparisons of naive UTC parameters with timestamptz columns are
        # independent of the server's default timezone (convention: naive UTC in Python, timestamptz in DB)
        if db_url.startswith("postgresql"):
            connect_args = {"options": "-c timezone=UTC"}

        _engine = create_engine(
            db_url,
            echo=False,
            connect_args=connect_args,
            pool_pre_ping=True,  # Verify connections before using
            pool_recycle=3600,   # Recycle connections after 1 hour
        )
        logger.debug("Database engine created")
    return _engine


def get_sessionmaker() -> sessionmaker:
    """Get or create session maker."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,  # Objects remain readable after session close
            bind=get_engine(),
        )
    return _SessionLocal


@contextmanager
def get_db() -> Generator[Session, None, None]:
    """Get database session context manager.

    Usage:
        with get_db() as db:
            signals = db.query(TradeSignal).all()
    """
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


def get_pending_signals(db: Session):
    """Get all pending signals."""
    from shared.models import TradeSignal, SignalStatus

    return db.query(TradeSignal).filter(
        TradeSignal.status == SignalStatus.PENDING.value
    ).all()


def get_open_positions(db: Session):
    """Get all open positions."""
    from shared.models import ExecutedTrade, TradeStatus

    return db.query(ExecutedTrade).filter(
        ExecutedTrade.status == TradeStatus.OPEN.value
    ).all()


def get_signal_by_id(db: Session, signal_id: int):
    """Get signal by ID."""
    from shared.models import TradeSignal

    return db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()


def get_trade_history(db: Session, limit: int = 100):
    """Get trade history ordered by date."""
    from shared.models import ExecutedTrade, TradeStatus

    return (
        db.query(ExecutedTrade)
        .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
        .order_by(ExecutedTrade.closed_at.desc())
        .limit(limit)
        .all()
    )
