"""Opt-in pgvector checks against a migrated, disposable PostgreSQL database."""

import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url

from app.core.db import Database
from app.db.models import GARMENT_VECTOR_DIM, GarmentRow
from app.db.repositories import create_garment
from app.integration.pg_vectors import PgGarmentVectorStore
from app.shared.models import Category, Tags


def test_garment_vectors_share_storage_and_filter_by_user_category_and_model():
    url = os.environ.get("XCLOSET_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires a disposable, migrated PostgreSQL database")
    assert make_url(url).get_backend_name() == "postgresql"
    owner, other = (f"vector_{uuid4().hex}" for _ in range(2))
    writer, reader = Database(url), Database(url)
    first = [1.0, 0.0] + [0.0] * (GARMENT_VECTOR_DIM - 2)
    second = [0.0, 1.0] + [0.0] * (GARMENT_VECTOR_DIM - 2)

    async def exercise():
        with reader.engine.connect() as connection:
            assert connection.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        tags = Tags(category=Category.top, color="white")
        near = create_garment(writer, owner, "test-img-near", "/media/near.jpg", tags)
        far = create_garment(writer, owner, "test-img-far", "/media/far.jpg", tags)
        uploading = PgGarmentVectorStore(writer, model="test-embed")
        searching = PgGarmentVectorStore(reader, model="test-embed")
        for item, vector in ((far, second), (near, first)):
            await uploading.upsert_garment(
                owner, garment_id=item.garment_id, category=Category.top,
                vector=vector, model="test-embed",
            )
        result = await searching.search_garments(owner, category="top", vector=first, limit=2)
        assert [garment_id for garment_id, _ in result] == [near.garment_id, far.garment_id]
        assert [score for _, score in result] == pytest.approx([1.0, 0.0])
        assert not await searching.search_garments(other, category="top", vector=first, limit=2)
        assert not await PgGarmentVectorStore(reader, model="new-model").indexed_categories(owner)
        await uploading.upsert_garment(
            other, garment_id=near.garment_id, category="bottom", vector=second, model="test-embed"
        )
        assert not await searching.indexed_garments(other)
        await uploading.upsert_garment(
            owner, garment_id=near.garment_id, category="bottom", vector=first, model="test-embed"
        )
        assert await searching.indexed_categories(owner) == {
            near.garment_id: "bottom", far.garment_id: "top",
        }
        assert await searching.search_garments(owner, category="top", vector=first, limit=2) == [
            (far.garment_id, pytest.approx(0.0)),
        ]

    try:
        asyncio.run(exercise())
    finally:
        with writer.session() as session:
            session.execute(delete(GarmentRow).where(GarmentRow.user_id.in_((owner, other))))
        writer.dispose()
        reader.dispose()
