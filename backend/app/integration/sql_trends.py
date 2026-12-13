"""SQL implementation of the trend case repository port."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy import case, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.db import Database
from app.core.time import now_utc_naive
from app.db.models import TrendCaseRow
from app.liuboyuan.trends import TrendCase, _dedupe_key


_TREND_VECTOR_DIMENSION = 512


class TextEmbedder(Protocol):
    model: str

    async def embed_text(self, text: str) -> list[float]: ...


class SqlTrendRepository:
    def __init__(self, db: Database, text_embedder: TextEmbedder | None = None) -> None:
        self.db = db
        self.text_embedder = text_embedder

    async def insert_new(self, user_id: str, cases: Sequence[TrendCase]) -> list[TrendCase]:
        row = TrendCaseRow
        insert = pg_insert if self.db.engine.dialect.name == "postgresql" else sqlite_insert
        created: list[TrendCase] = []
        with self.db.session() as session:
            for item in cases:
                source_key = hashlib.sha256(json.dumps(_dedupe_key(item)).encode()).hexdigest()
                statement = (
                    insert(row)
                    .values(
                        case_id=item.case_id, user_id=user_id, source_key=source_key,
                        scene=item.scene, season=item.season, payload=item.model_dump(mode="json"),
                        created_at=now_utc_naive(),
                    )
                    .on_conflict_do_nothing(index_elements=[row.user_id, row.source_key])
                )
                if session.execute(statement).rowcount == 1:
                    created.append(item)
        return created

    async def list_desc(self, user_id: str, limit: int | None = None) -> list[TrendCase]:
        if limit is not None and limit <= 0:
            return []
        row = TrendCaseRow
        query = (
            select(row.payload)
            .where(row.user_id == user_id)
            .order_by(row.created_at.desc(), row.case_id.desc())
            .limit(limit)
        )
        with self.db.session() as session:
            return [TrendCase.model_validate(item) for item in session.scalars(query)]

    async def _semantic_search(
        self,
        user_id: str,
        scene: str,
        season: str | None,
        limit: int,
        include_untyped: bool,
    ) -> list[TrendCase]:
        if self.db.engine.dialect.name != "postgresql":
            raise ValueError("Semantic trend search requires PostgreSQL")
        embedder = self.text_embedder
        if embedder is None:
            raise RuntimeError("Semantic trend search requires a text embedder")
        model = getattr(embedder, "model", None)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Text embedder model identifier is required")
        model = model.strip()

        row = TrendCaseRow
        scope = [row.user_id == user_id]
        scope.append(
            or_(row.scene == scene, row.scene.is_(None))
            if include_untyped
            else row.scene == scene
        )
        if season is not None:
            scope.append(or_(row.season == season, row.season.is_(None)))

        with self.db.session() as session:
            pending = list(
                session.execute(
                    select(row.case_id, row.payload).where(
                        *scope,
                        or_(
                            row.embedding.is_(None),
                            row.embedding_model.is_(None),
                            row.embedding_model != model,
                        ),
                    )
                )
            )

        for case_id, payload in pending:
            vector = _validate_vector(await embedder.embed_text(_payload_text(payload)))
            with self.db.session() as session:
                session.execute(
                    update(row)
                    .where(row.user_id == user_id, row.case_id == case_id)
                    .values(embedding=vector, embedding_model=model)
                )

        vector = _validate_vector(await embedder.embed_text(f"{scene} outfit {season or ''}"))
        distance = row.embedding.cosine_distance(vector)
        with self.db.session() as session:
            values = session.scalars(
                select(row.payload)
                .where(
                    *scope,
                    row.embedding_model == model,
                    row.embedding.is_not(None),
                )
                .order_by(distance, row.created_at.desc(), row.case_id)
                .limit(limit)
            ).all()
        return [TrendCase.model_validate(value) for value in values]

    async def search(
        self, user_id: str, scene: str, season: str | None, limit: int,
        *, include_untyped: bool = True,
    ) -> list[TrendCase]:
        if limit <= 0:
            return []
        if self.text_embedder is not None:
            return await self._semantic_search(user_id, scene, season, limit, include_untyped)
        row = TrendCaseRow
        scene_match = row.scene == scene
        query = select(row.payload).where(row.user_id == user_id)
        query = query.where(or_(scene_match, row.scene.is_(None)) if include_untyped else scene_match)
        if season is not None:
            query = query.where(or_(row.season == season, row.season.is_(None)))
        query = query.order_by(
            case((scene_match, 0), else_=1), row.created_at.desc(), row.case_id.desc()
        ).limit(limit)
        with self.db.session() as session:
            return [TrendCase.model_validate(item) for item in session.scalars(query)]


def _payload_text(payload: dict[str, Any]) -> str:
    parts = [str(payload.get(key) or "") for key in ("summary", "style", "scene", "season")]
    tags = payload.get("tags")
    if isinstance(tags, Sequence) and not isinstance(tags, str):
        parts.extend(str(tag) for tag in tags if tag)
    elif tags:
        parts.append(str(tags))
    return " ".join(part for part in parts if part).strip()


def _validate_vector(vector: Sequence[float]) -> list[float]:
    values = [float(value) for value in vector]
    if len(values) != _TREND_VECTOR_DIMENSION:
        raise ValueError("Trend embedding must contain 512 values")
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Trend embedding contains a non-finite value")
    norm = math.sqrt(sum(value * value for value in values))
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError("Trend embedding must be non-zero")
    return values
