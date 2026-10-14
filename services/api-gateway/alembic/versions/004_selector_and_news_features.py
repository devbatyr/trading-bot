"""Replace llm_grade/llm_analysis with news_features and selector audit columns

Revision ID: 004
Revises: 003
Create Date: 2026-10-14 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers
revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("trade_signals", sa.Column("news_features", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("trade_signals", sa.Column("selector_score", sa.Float(), nullable=True))
    op.add_column("trade_signals", sa.Column("selector_rank", sa.Integer(), nullable=True))
    op.add_column("trade_signals", sa.Column("selector_model_version", sa.Text(), nullable=True))
    op.add_column("trade_signals", sa.Column("decision_source", sa.Text(), nullable=True))

    # Old LLM grades/analyses are discarded (clean start, see ROADMAP phase 0)
    op.drop_column("trade_signals", "llm_analysis")
    op.drop_column("trade_signals", "llm_grade")


def downgrade() -> None:
    op.add_column("trade_signals", sa.Column("llm_grade", sa.String(length=10), nullable=True))
    op.add_column("trade_signals", sa.Column("llm_analysis", postgresql.JSON(astext_type=sa.Text()), nullable=True))

    op.drop_column("trade_signals", "decision_source")
    op.drop_column("trade_signals", "selector_model_version")
    op.drop_column("trade_signals", "selector_rank")
    op.drop_column("trade_signals", "selector_score")
    op.drop_column("trade_signals", "news_features")
