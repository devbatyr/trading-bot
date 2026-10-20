"""Label fields for dataset contract 1.2: reach_1r and execution counts/notionals by type

Revision ID: 008
Revises: 007
Create Date: 2026-10-20 00:00:00.000000

Existing rows keep NULLs: they were labelled without these fields and are not exported under contract 1.2.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers
revision: str = "008"
down_revision: Union[str, None] = "007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = [
    ("reach_1r", sa.Boolean()),
    ("taker_fills", sa.Integer()),
    ("maker_fills", sa.Integer()),
    ("taker_notional_r", sa.Float()),
    ("maker_notional_r", sa.Float()),
]
TABLES = ("signal_outcomes", "replay_candidates")


def upgrade() -> None:
    for table in TABLES:
        for name, type_ in COLUMNS:
            op.add_column(table, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for table in TABLES:
        for name, _ in reversed(COLUMNS):
            op.drop_column(table, name)
