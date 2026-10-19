"""Text cards on signals, outcome labels (R-multiple), replay tables

Revision ID: 007
Revises: 006
Create Date: 2026-10-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    # trade_signals: card + raw news + signal time
    op.add_column("trade_signals", sa.Column("card_schema_version", sa.Text(), nullable=True))
    op.add_column("trade_signals", sa.Column("card_inputs", JSONB, nullable=True))
    op.add_column("trade_signals", sa.Column("card_text", sa.Text(), nullable=True))
    op.add_column("trade_signals", sa.Column("news_snapshot", JSONB, nullable=True))
    op.add_column("trade_signals", sa.Column("signal_ts", sa.DateTime(timezone=True), nullable=True))

    # signal_outcomes: R-multiple label
    op.add_column("signal_outcomes", sa.Column("r_multiple", sa.Float(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("mfe_r", sa.Float(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("mae_r", sa.Float(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("bars_to_outcome", sa.Integer(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("horizon_hours", sa.Integer(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("ambiguous_bar", sa.Boolean(), nullable=True))
    op.add_column("signal_outcomes", sa.Column("fees_r", sa.Float(), nullable=True))

    op.create_table(
        "replay_runs",
        sa.Column("run_id", sa.String(length=64), primary_key=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("date_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("date_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("params", JSONB, nullable=True),
        sa.Column("universe", JSONB, nullable=True),
        sa.Column("code_version", sa.String(length=64), nullable=True),
        sa.Column("card_schema_version", sa.String(length=20), nullable=True),
        sa.Column("candidates_count", sa.Integer(), nullable=False),
        sa.Column("symbols_total", sa.Integer(), nullable=False),
        sa.Column("symbols_done", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "replay_progress",
        sa.Column("run_id", sa.String(length=64), primary_key=True),
        sa.Column("symbol", sa.String(length=20), primary_key=True),
        sa.Column("last_as_of", sa.DateTime(timezone=True), nullable=True),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("candidates", sa.Integer(), nullable=False),
    )
    op.create_table(
        "replay_candidates",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("direction", sa.String(length=10), nullable=False),
        sa.Column("signal_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("stop_loss", sa.Float(), nullable=False),
        sa.Column("take_profit", sa.Float(), nullable=False),
        sa.Column("risk_reward_ratio", sa.Float(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("technical_score", sa.Float(), nullable=False),
        sa.Column("card_schema_version", sa.String(length=20), nullable=False),
        sa.Column("card_inputs", JSONB, nullable=False),
        sa.Column("card_text", sa.Text(), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=True),
        sa.Column("r_multiple", sa.Float(), nullable=True),
        sa.Column("mfe_r", sa.Float(), nullable=True),
        sa.Column("mae_r", sa.Float(), nullable=True),
        sa.Column("bars_to_outcome", sa.Integer(), nullable=True),
        sa.Column("horizon_hours", sa.Integer(), nullable=True),
        sa.Column("ambiguous_bar", sa.Boolean(), nullable=True),
        sa.Column("fees_r", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", "n", name="uq_replay_candidates_run_n"),
    )
    op.create_index("ix_replay_candidates_signal_ts", "replay_candidates", ["signal_ts"])
    op.create_index("ix_replay_candidates_symbol_signal_ts", "replay_candidates", ["symbol", "signal_ts"])


def downgrade() -> None:
    op.drop_table("replay_candidates")
    op.drop_table("replay_progress")
    op.drop_table("replay_runs")
    for col in ("fees_r", "ambiguous_bar", "horizon_hours", "bars_to_outcome", "mae_r", "mfe_r", "r_multiple"):
        op.drop_column("signal_outcomes", col)
    for col in ("signal_ts", "news_snapshot", "card_text", "card_inputs", "card_schema_version"):
        op.drop_column("trade_signals", col)
