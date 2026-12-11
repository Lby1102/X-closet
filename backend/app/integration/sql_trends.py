"""SQL implementation of the trend case repository port."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from sqlalchemy import case, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.db import Database
from app.core.time import now_utc_naive
from app.db.models import TrendCaseRow
from app.liuboyuan.trends import TrendCase, _dedupe_key


class SqlTrendRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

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

    async def search(
        self, user_id: str, scene: str, season: str | None, limit: int,
        *, include_untyped: bool = True,
    ) -> list[TrendCase]:
        if limit <= 0:
            return []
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
