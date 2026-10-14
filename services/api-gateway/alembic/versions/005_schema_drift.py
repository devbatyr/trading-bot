"""Bring the migrated schema in line with the SQLAlchemy models (schema drift)

Before this revision `alembic upgrade head` on an empty database produced a schema that differed from
shared.models: executed_trades lacked the smart-position columns, signal_outcomes.decision_quadrant and the
calibration_logs table only appeared because services call create_all() at start-up, several NOT NULL
constraints and unique indexes were missing, etc.

The migration is idempotent (it inspects the database first), so it also works on databases where some of these
objects were already created by create_all() or by hand. Datetime columns stay TIMESTAMP WITH TIME ZONE
(convention: naive UTC in Python, timestamptz in the DB, session timezone UTC); env.py ignores that difference.

Revision ID: 005
Revises: 004
Create Date: 2026-10-14 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _insp():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _insp().has_table(name)


def _columns(table: str) -> dict:
    return {c["name"]: c for c in _insp().get_columns(table)}


def _indexes(table: str) -> dict:
    return {i["name"]: i for i in _insp().get_indexes(table)}


def _unique_constraints(table: str) -> set:
    return {c["name"] for c in _insp().get_unique_constraints(table)}


# (table, column, backfill SQL for existing NULLs = the model's Python default)
NOT_NULL_FIXES = [
    ("daily_pnl", "total_trades", "0"),
    ("daily_pnl", "winning_trades", "0"),
    ("daily_pnl", "losing_trades", "0"),
    ("daily_pnl", "gross_pnl", "0"),
    ("daily_pnl", "fees", "0"),
    ("daily_pnl", "net_pnl", "0"),
    ("executed_trades", "status", "'open'"),
    ("executed_trades", "stop_loss_triggered", "false"),
    ("executed_trades", "take_profit_triggered", "false"),
    ("executed_trades", "leverage", "1"),
    ("executed_trades", "fees_paid", "0"),
    ("executed_trades", "opened_at", "now()"),
    ("market_contexts", "timestamp", "now()"),
    ("market_data_cache", "cached_at", "now()"),
    ("market_data_cache", "is_overnight_snapshot", "false"),
    ("signal_outcomes", "outcome", "'pending'"),
    ("signal_outcomes", "window_hours", "4"),
    ("system_state", "updated_at", "now()"),
    ("trade_signals", "status", "'pending'"),
    ("trade_signals", "leverage", "1"),
    ("trade_signals", "outcome_recorded", "false"),
    ("trade_signals", "created_at", "now()"),
    ("user_settings", "risk_per_trade", "0.02"),
    ("user_settings", "max_positions", "5"),
    ("user_settings", "leverage", "3"),
    ("user_settings", "auto_approve_threshold", "0"),
    ("user_settings", "updated_at", "now()"),
]

# (table, column, type, nullable, server_default) added to executed_trades by SmartPositionManager
EXECUTED_TRADES_COLUMNS = [
    ("tp1_hit", sa.Boolean(), False, sa.false()),
    ("tp2_hit", sa.Boolean(), False, sa.false()),
    ("is_breakeven", sa.Boolean(), False, sa.false()),
    ("trailing_stop_active", sa.Boolean(), False, sa.false()),
    ("trailing_stop_price", sa.Float(), True, None),
    ("highest_price", sa.Float(), True, None),
    ("lowest_price", sa.Float(), True, None),
    ("remaining_quantity", sa.Float(), True, None),
    ("partial_pnl", sa.Float(), False, sa.text("0")),
]


def _make_unique_index(table: str, column: str, index_name: str, constraint_name: str) -> None:
    """Model says unique=True, index=True -> one unique index (migration 001 made a constraint + plain index)."""
    if constraint_name in _unique_constraints(table):
        op.drop_constraint(constraint_name, table, type_="unique")
    existing = _indexes(table).get(index_name)
    if existing is not None and not existing.get("unique"):
        op.drop_index(index_name, table_name=table)
        existing = None
    if existing is None:
        op.create_index(index_name, table, [column], unique=True)


def upgrade() -> None:
    # 1. calibration_logs (previously only created by create_all at service start-up)
    if not _has_table("calibration_logs"):
        op.create_table(
            "calibration_logs",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("parameter_name", sa.String(length=50), nullable=False),
            sa.Column("old_value", sa.Float(), nullable=False),
            sa.Column("new_value", sa.Float(), nullable=False),
            sa.Column("change_pct", sa.Float(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("auto_calibrated", sa.Boolean(), nullable=False),
            sa.Column("metrics_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    indexes = _indexes("calibration_logs")
    if "ix_calibration_logs_parameter_name" not in indexes:
        op.create_index("ix_calibration_logs_parameter_name", "calibration_logs", ["parameter_name"])
    if "ix_calibration_logs_created_at" not in indexes:
        op.create_index("ix_calibration_logs_created_at", "calibration_logs", ["created_at"])

    # 2. missing columns
    existing = _columns("executed_trades")
    for name, type_, nullable, server_default in EXECUTED_TRADES_COLUMNS:
        if name not in existing:
            op.add_column(
                "executed_trades",
                sa.Column(name, type_, nullable=nullable, server_default=server_default),
            )
    if "decision_quadrant" not in _columns("signal_outcomes"):
        op.add_column("signal_outcomes", sa.Column("decision_quadrant", sa.String(length=30), nullable=True))
    if "ix_signal_outcomes_decision_quadrant" not in _indexes("signal_outcomes"):
        op.create_index("ix_signal_outcomes_decision_quadrant", "signal_outcomes", ["decision_quadrant"])

    # 3. NOT NULL as in the models (existing NULLs get the model default first)
    for table, column, default_sql in NOT_NULL_FIXES:
        if _columns(table)[column]["nullable"]:
            op.execute(sa.text(f'UPDATE "{table}" SET "{column}" = {default_sql} WHERE "{column}" IS NULL'))
            op.alter_column(table, column, nullable=False)

    # 4. system_state.value is nullable in the model
    if not _columns("system_state")["value"]["nullable"]:
        op.alter_column("system_state", "value", nullable=True)

    # 5. unique indexes instead of unique constraint + plain index
    _make_unique_index("daily_pnl", "date", "ix_daily_pnl_date", "daily_pnl_date_key")
    _make_unique_index("system_state", "key", "ix_system_state_key", "system_state_key_key")

    # 6. index that exists in no model
    if "ix_market_data_cache_overnight" in _indexes("market_data_cache"):
        op.drop_index("ix_market_data_cache_overnight", table_name="market_data_cache")


def downgrade() -> None:
    # 6.
    if "ix_market_data_cache_overnight" not in _indexes("market_data_cache"):
        op.create_index("ix_market_data_cache_overnight", "market_data_cache", ["is_overnight_snapshot"])

    # 5. back to constraint + plain index (as created by 001)
    for table, column, index_name, constraint_name in (
        ("system_state", "key", "ix_system_state_key", "system_state_key_key"),
        ("daily_pnl", "date", "ix_daily_pnl_date", "daily_pnl_date_key"),
    ):
        op.drop_index(index_name, table_name=table)
        op.create_index(index_name, table, [column], unique=False)
        op.create_unique_constraint(constraint_name, table, [column])

    # 4.
    op.execute(sa.text("UPDATE system_state SET value = '{}'::json WHERE value IS NULL"))
    op.alter_column("system_state", "value", nullable=False)

    # 3.
    for table, column, _ in reversed(NOT_NULL_FIXES):
        op.alter_column(table, column, nullable=True)

    # 2.
    op.drop_index("ix_signal_outcomes_decision_quadrant", table_name="signal_outcomes")
    op.drop_column("signal_outcomes", "decision_quadrant")
    for name, *_ in reversed(EXECUTED_TRADES_COLUMNS):
        op.drop_column("executed_trades", name)

    # 1.
    op.drop_table("calibration_logs")
