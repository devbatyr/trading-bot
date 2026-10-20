"""Replay (historical) data: separate from the live trade_signals so it never touches trading tables."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.base import Base


class ReplayRun(Base):
    """One replay execution (period, symbol universe, code version)."""
    __tablename__ = "replay_runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")  # running / done / failed
    date_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    date_to: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    params: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    universe: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)  # {"2026-01": ["BTCUSDT", ...], ...}
    code_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # git rev-parse HEAD
    card_schema_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    candidates_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    symbols_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    symbols_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class ReplayProgress(Base):
    """Resume point: last processed as_of per (run, symbol)."""
    __tablename__ = "replay_progress"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    last_as_of: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    candidates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ReplayCandidate(Base):
    """A signal the scanner would have produced at signal_ts, with its text card and outcome label."""
    __tablename__ = "replay_candidates"
    __table_args__ = (
        UniqueConstraint("run_id", "n", name="uq_replay_candidates_run_n"),
        Index("ix_replay_candidates_symbol_signal_ts", "symbol", "signal_ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    n: Mapped[int] = mapped_column(Integer, nullable=False)  # sequence number within the run (ordered by signal_ts, symbol)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    signal_ts: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    stop_loss: Mapped[float] = mapped_column(Float, nullable=False)
    take_profit: Mapped[float] = mapped_column(Float, nullable=False)
    risk_reward_ratio: Mapped[float] = mapped_column(Float, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    technical_score: Mapped[float] = mapped_column(Float, nullable=False)
    card_schema_version: Mapped[str] = mapped_column(String(20), nullable=False)
    card_inputs: Mapped[dict] = mapped_column(JSONB, nullable=False)
    card_text: Mapped[str] = mapped_column(Text, nullable=False)

    # Label (same fields as signal_outcomes)
    outcome: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    r_multiple: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mfe_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mae_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    bars_to_outcome: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    horizon_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    ambiguous_bar: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    fees_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    reach_1r: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    taker_fills: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    maker_fills: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    taker_notional_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    maker_notional_r: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
