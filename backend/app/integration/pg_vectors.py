"""PostgreSQL implementation of the garment vector store port."""

from __future__ import annotations

import math
from collections.abc import Sequence

from sqlalchemy import literal, select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import Database
from app.db.models import GARMENT_VECTOR_DIM, GarmentRow, GarmentVectorRow
from app.liuboyuan.wardrobe import category_value


class PgGarmentVectorStore:
    def __init__(self, db: Database, *, model: str) -> None:
        self.db = db
        self.model = model

    @staticmethod
    def _embedding(vector: Sequence[float]) -> list[float]:
        values = [float(value) for value in vector]
        if len(values) != GARMENT_VECTOR_DIM or not all(map(math.isfinite, values)):
            raise ValueError("Invalid garment embedding dimension or values")
        if not any(values):
            raise ValueError("A zero vector has no cosine similarity")
        return values

    async def upsert_garment(
        self, user_id: str, *, garment_id: str, category: str,
        vector: Sequence[float], model: str,
    ) -> None:
        if model != self.model:
            raise ValueError("Garment embedding model does not match the store")
        row = GarmentVectorRow
        source = select(
            GarmentRow.garment_id,
            GarmentRow.user_id,
            literal(model),
            literal(category_value(category)),
            literal(self._embedding(vector), type_=row.__table__.c.embedding.type),
        ).where(GarmentRow.garment_id == garment_id, GarmentRow.user_id == user_id)
        statement = insert(row).from_select(
            ["garment_id", "user_id", "model", "category", "embedding"], source
        )
        statement = statement.on_conflict_do_update(
            index_elements=[row.garment_id],
            set_={
                "model": statement.excluded.model,
                "category": statement.excluded.category,
                "embedding": statement.excluded.embedding,
            },
            where=row.user_id == statement.excluded.user_id,
        )
        with self.db.session() as session:
            session.execute(statement)

    async def search_garments(
        self, user_id: str, *, category: str, vector: Sequence[float], limit: int,
    ) -> list[tuple[str, float]]:
        if limit <= 0:
            return []
        row = GarmentVectorRow
        distance = row.embedding.cosine_distance(self._embedding(vector))
        query = (
            select(row.garment_id, distance)
            .where(
                row.user_id == user_id,
                row.model == self.model,
                row.category == category_value(category),
            )
            .order_by(distance, row.garment_id)
            .limit(limit)
        )
        with self.db.session() as session:
            return [
                (garment_id, max(-1.0, min(1.0, 1.0 - float(value))))
                for garment_id, value in session.execute(query)
            ]

    async def indexed_garments(self, user_id: str) -> set[str]:
        return set(await self.indexed_categories(user_id))

    async def indexed_categories(self, user_id: str) -> dict[str, str]:
        row = GarmentVectorRow
        query = select(row.garment_id, row.category).where(
            row.user_id == user_id, row.model == self.model
        )
        with self.db.session() as session:
            return {garment_id: category for garment_id, category in session.execute(query)}
