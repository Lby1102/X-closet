"""Persist garment embeddings in PostgreSQL with pgvector."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "garment_vectors",
        sa.Column(
            "garment_id", sa.String(64),
            sa.ForeignKey("garments.garment_id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("embedding", Vector(512).with_variant(sa.JSON(), "sqlite"), nullable=False),
    )
    op.create_index(
        "ix_garment_vectors_lookup", "garment_vectors", ["user_id", "model", "category"]
    )


def downgrade() -> None:
    op.drop_table("garment_vectors")
