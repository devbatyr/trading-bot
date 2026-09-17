"""Add trader_actions table and extend trade_signals and executed_trades for audit trail

Revision ID: 003
Revises: 002
Create Date: 2026-09-17 22:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create trader_actions audit table
    op.create_table(
        "trader_actions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.Integer(), nullable=True),
        sa.Column("trade_id", sa.Integer(), nullable=True),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=True),
        sa.Column("telegram_username", sa.String(length=100), nullable=True),
        sa.Column("action_type", sa.String(length=50), nullable=False),
        sa.Column("reaction_time_seconds", sa.Integer(), nullable=True),
        sa.Column("reject_reason", sa.String(length=100), nullable=True),
        sa.Column("close_reason", sa.String(length=100), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("market_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("pnl_at_action", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["trade_signals.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["trade_id"],
            ["executed_trades.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_trader_actions_signal_id", "trader_actions", ["signal_id"])
    op.create_index("ix_trader_actions_trade_id", "trader_actions", ["trade_id"])
    op.create_index("ix_trader_actions_telegram_user_id", "trader_actions", ["telegram_user_id"])
    op.create_index("ix_trader_actions_action_type", "trader_actions", ["action_type"])
    op.create_index("ix_trader_actions_created_at", "trader_actions", ["created_at"])

    # 2. Extend trade_signals with audit and LLM fields
    op.add_column("trade_signals", sa.Column("rejected_at", sa.DateTime(), nullable=True))
    op.add_column("trade_signals", sa.Column("reject_reason", sa.String(length=100), nullable=True))
    op.add_column("trade_signals", sa.Column("reaction_time_seconds", sa.Integer(), nullable=True))
    op.add_column("trade_signals", sa.Column("llm_grade", sa.String(length=10), nullable=True))
    op.add_column("trade_signals", sa.Column("llm_analysis", postgresql.JSON(astext_type=sa.Text()), nullable=True))

    # 3. Extend executed_trades with manual close tracking
    op.add_column("executed_trades", sa.Column("manually_closed", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("executed_trades", sa.Column("close_reason", sa.String(length=100), nullable=True))
    op.add_column("executed_trades", sa.Column("closed_by_user_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    # 3. Drop columns from executed_trades
    op.drop_column("executed_trades", "closed_by_user_id")
    op.drop_column("executed_trades", "close_reason")
    op.drop_column("executed_trades", "manually_closed")

    # 2. Drop columns from trade_signals
    op.drop_column("trade_signals", "llm_analysis")
    op.drop_column("trade_signals", "llm_grade")
    op.drop_column("trade_signals", "reaction_time_seconds")
    op.drop_column("trade_signals", "reject_reason")
    op.drop_column("trade_signals", "rejected_at")

    # 1. Drop trader_actions table and indexes
    op.drop_index("ix_trader_actions_created_at", table_name="trader_actions")
    op.drop_index("ix_trader_actions_action_type", table_name="trader_actions")
    op.drop_index("ix_trader_actions_telegram_user_id", table_name="trader_actions")
    op.drop_index("ix_trader_actions_trade_id", table_name="trader_actions")
    op.drop_index("ix_trader_actions_signal_id", table_name="trader_actions")
    op.drop_table("trader_actions")
