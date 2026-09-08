"""Add system_state and extend market_data_cache

Revision ID: 002
Revises: 001
Create Date: 2026-09-08 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # system_state table - persists mode across restarts
    op.create_table(
        "system_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(50), nullable=False, unique=True),
        sa.Column("value", postgresql.JSON(), nullable=False, default=dict),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_system_state_key", "system_state", ["key"])

    # Seed default mode = auto (time-based)
    op.execute(
        """
        INSERT INTO system_state (key, value)
        VALUES ('trading_mode', '{"mode": "active", "source": "auto", "override_until": null}')
    """
    )

    # Extend market_data_cache for overnight snapshots
    op.add_column("market_data_cache", sa.Column("price", sa.Float(), nullable=True))
    op.add_column(
        "market_data_cache", sa.Column("volume_24h", sa.Float(), nullable=True)
    )
    op.add_column(
        "market_data_cache", sa.Column("funding_rate", sa.Float(), nullable=True)
    )
    op.add_column(
        "market_data_cache", sa.Column("open_interest", sa.Float(), nullable=True)
    )
    op.add_column(
        "market_data_cache",
        sa.Column("long_liquidation_4h", sa.Float(), nullable=True),
    )
    op.add_column(
        "market_data_cache",
        sa.Column("short_liquidation_4h", sa.Float(), nullable=True),
    )
    op.add_column(
        "market_data_cache",
        sa.Column("is_overnight_snapshot", sa.Boolean(), default=False),
    )
    op.create_index(
        "ix_market_data_cache_overnight",
        "market_data_cache",
        ["is_overnight_snapshot"],
    )


def downgrade() -> None:
    op.drop_index("ix_market_data_cache_overnight", table_name="market_data_cache")
    op.drop_column("market_data_cache", "is_overnight_snapshot")
    op.drop_column("market_data_cache", "short_liquidation_4h")
    op.drop_column("market_data_cache", "long_liquidation_4h")
    op.drop_column("market_data_cache", "open_interest")
    op.drop_column("market_data_cache", "funding_rate")
    op.drop_column("market_data_cache", "volume_24h")
    op.drop_column("market_data_cache", "price")
    op.drop_index("ix_system_state_key", table_name="system_state")
    op.drop_table("system_state")
