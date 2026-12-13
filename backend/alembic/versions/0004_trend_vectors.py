"""Add optional CLIP text vectors to existing trend cases."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_VECTOR_DIMENSION = 512


def upgrade() -> None:
    op.add_column(
        "trend_cases",
        sa.Column(
            "embedding",
            Vector(_VECTOR_DIMENSION).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
    )
    op.add_column(
        "trend_cases",
        sa.Column("embedding_model", sa.String(128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("trend_cases", "embedding_model")
    op.drop_column("trend_cases", "embedding")
