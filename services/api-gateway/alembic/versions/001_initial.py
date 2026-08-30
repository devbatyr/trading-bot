"""Initial migration

Revision ID: 001
Revises:
Create Date: 2026-08-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create trade_signals table
    op.create_table(
        "trade_signals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), default="pending"),
        sa.Column("entry_price", sa.Float(), nullable=True),
        sa.Column("stop_loss", sa.Float(), nullable=True),
        sa.Column("take_profit", sa.Float(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column("risk_reward_ratio", sa.Float(), nullable=True),
        sa.Column("risk_percent", sa.Float(), nullable=True),
        sa.Column("technical_analysis", postgresql.JSON(), default=dict),
        sa.Column("ai_reasoning", sa.Text(), nullable=True),
        sa.Column("indicators", postgresql.JSON(), default=dict),
        sa.Column("news_sentiment", postgresql.JSON(), default=dict),
        sa.Column("position_size", sa.Float(), nullable=True),
        sa.Column("leverage", sa.Integer(), default=1),
        sa.Column("higher_tf_trend", sa.String(20), nullable=True),
        sa.Column("funding_rate", sa.Float(), nullable=True),
        sa.Column("funding_adjustment", sa.Float(), nullable=True),
        sa.Column("btc_correlation_at_signal", sa.String(20), nullable=True),
        sa.Column("outcome_recorded", sa.Boolean(), default=False),
        sa.Column("created_at", sa.DateTime(timezone=True), default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_trade_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_trade_signals_symbol", "trade_signals", ["symbol"])
    op.create_index("ix_trade_signals_status", "trade_signals", ["status"])

    # Create executed_trades table
    op.create_table(
        "executed_trades",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.Integer(), nullable=True),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), default="open"),
        sa.Column("entry_order_id", sa.String(100), nullable=True),
        sa.Column("entry_price", sa.Float(), nullable=True),
        sa.Column("entry_quantity", sa.Float(), nullable=True),
        sa.Column("entry_filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_order_id", sa.String(100), nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("exit_quantity", sa.Float(), nullable=True),
        sa.Column("exit_filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stop_loss_order_id", sa.String(100), nullable=True),
        sa.Column("stop_loss_price", sa.Float(), nullable=True),
        sa.Column("stop_loss_triggered", sa.Boolean(), default=False),
        sa.Column("take_profit_order_id", sa.String(100), nullable=True),
        sa.Column("take_profit_price", sa.Float(), nullable=True),
        sa.Column("take_profit_triggered", sa.Boolean(), default=False),
        sa.Column("leverage", sa.Integer(), default=1),
        sa.Column("margin_used", sa.Float(), nullable=True),
        sa.Column("realized_pnl", sa.Float(), nullable=True),
        sa.Column("realized_pnl_percent", sa.Float(), nullable=True),
        sa.Column("fees_paid", sa.Float(), default=0.0),
        sa.Column("outcome_id", sa.Integer(), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), default=sa.func.now()),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_executed_trades_symbol", "executed_trades", ["symbol"])
    op.create_index("ix_executed_trades_status", "executed_trades", ["status"])

    # Create signal_outcomes table
    op.create_table(
        "signal_outcomes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.Integer(), nullable=False, unique=True),
        sa.Column("outcome", sa.String(20), default="pending"),
        sa.Column("max_profit_pct", sa.Float(), nullable=True),
        sa.Column("max_loss_pct", sa.Float(), nullable=True),
        sa.Column("final_price", sa.Float(), nullable=True),
        sa.Column("window_hours", sa.Integer(), default=4),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    # Create market_contexts table
    op.create_table(
        "market_contexts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.Integer(), nullable=False, unique=True),
        sa.Column("btc_1h_trend", sa.String(20), nullable=True),
        sa.Column("btc_4h_trend", sa.String(20), nullable=True),
        sa.Column("funding_rate", sa.Float(), nullable=True),
        sa.Column("funding_annualized", sa.Float(), nullable=True),
        sa.Column("open_interest", sa.Float(), nullable=True),
        sa.Column("oi_change_24h", sa.Float(), nullable=True),
        sa.Column("long_liquidation_4h", sa.Float(), nullable=True),
        sa.Column("short_liquidation_4h", sa.Float(), nullable=True),
        sa.Column("market_structure", sa.String(20), nullable=True),
        sa.Column("bos", sa.Boolean(), nullable=True),
        sa.Column("choch", sa.Boolean(), nullable=True),
        sa.Column("timestamp", sa.DateTime(timezone=True), default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )

    # Create daily_pnl table
    op.create_table(
        "daily_pnl",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("date", sa.DateTime(timezone=True), nullable=False, unique=True),
        sa.Column("total_trades", sa.Integer(), default=0),
        sa.Column("winning_trades", sa.Integer(), default=0),
        sa.Column("losing_trades", sa.Integer(), default=0),
        sa.Column("gross_pnl", sa.Float(), default=0.0),
        sa.Column("fees", sa.Float(), default=0.0),
        sa.Column("net_pnl", sa.Float(), default=0.0),
        sa.Column("starting_balance", sa.Float(), nullable=True),
        sa.Column("ending_balance", sa.Float(), nullable=True),
        sa.Column("win_rate", sa.Float(), nullable=True),
        sa.Column("profit_factor", sa.Float(), nullable=True),
        sa.Column("max_drawdown", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_daily_pnl_date", "daily_pnl", ["date"])

    # Create market_data_cache table
    op.create_table(
        "market_data_cache",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("timeframe", sa.String(10), nullable=False),
        sa.Column("data", postgresql.JSON(), nullable=False),
        sa.Column("cached_at", sa.DateTime(timezone=True), default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_market_data_cache_symbol", "market_data_cache", ["symbol"])

    # Create user_settings table
    op.create_table(
        "user_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("risk_per_trade", sa.Float(), default=0.02),
        sa.Column("max_positions", sa.Integer(), default=5),
        sa.Column("leverage", sa.Integer(), default=3),
        sa.Column("auto_approve_threshold", sa.Float(), default=0.0),
        sa.Column("updated_at", sa.DateTime(timezone=True), default=sa.func.now(), onupdate=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )

    # Add foreign key constraints
    op.create_foreign_key(
        "fk_trade_signals_executed_trade",
        "trade_signals",
        "executed_trades",
        ["executed_trade_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_executed_trades_signal",
        "executed_trades",
        "trade_signals",
        ["signal_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_executed_trades_outcome",
        "executed_trades",
        "signal_outcomes",
        ["outcome_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_signal_outcomes_signal",
        "signal_outcomes",
        "trade_signals",
        ["signal_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_market_contexts_signal",
        "market_contexts",
        "trade_signals",
        ["signal_id"],
        ["id"],
    )


def downgrade() -> None:
    # Drop foreign keys
    op.drop_constraint("fk_market_contexts_signal", "market_contexts")
    op.drop_constraint("fk_signal_outcomes_signal", "signal_outcomes")
    op.drop_constraint("fk_executed_trades_outcome", "executed_trades")
    op.drop_constraint("fk_executed_trades_signal", "executed_trades")
    op.drop_constraint("fk_trade_signals_executed_trade", "trade_signals")

    # Drop tables
    op.drop_table("user_settings")
    op.drop_table("market_data_cache")
    op.drop_table("daily_pnl")
    op.drop_table("market_contexts")
    op.drop_table("signal_outcomes")
    op.drop_table("executed_trades")
    op.drop_table("trade_signals")
