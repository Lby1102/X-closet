"""Persist collected trend cases independently of the Worker process."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trend_cases",
        sa.Column("case_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("source_key", sa.String(64), nullable=False),
        sa.Column("scene", sa.String(32), nullable=True),
        sa.Column("season", sa.String(32), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "source_key", name="uq_trend_case_source"),
    )
    op.create_index("ix_trend_cases_lookup", "trend_cases", ["user_id", "scene", "season"])


def downgrade() -> None:
    op.drop_table("trend_cases")
