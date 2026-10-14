"""Index market_data_cache.is_overnight_snapshot (morning briefing filters on it)

Revision ID: 006
Revises: 005
Create Date: 2026-10-15 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers
revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "ix_market_data_cache_is_overnight_snapshot"


def upgrade() -> None:
    if INDEX not in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("market_data_cache")}:
        op.create_index(INDEX, "market_data_cache", ["is_overnight_snapshot"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name="market_data_cache")
