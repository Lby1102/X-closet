"""Independent PostgreSQL acceptance for semantic trend retrieval."""

from __future__ import annotations

import asyncio
import math
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db import Database
from app.db.models import TrendCaseRow
from app.integration.sql_trends import SqlTrendRepository
from app.liuboyuan.embedding_api import CLIP_MODEL, CLIP_REVISION, EmbeddingUnavailable, _runtime
from app.liuboyuan.text_embedding import LocalClipTextEmbedder
from app.liuboyuan.trends import TrendCase, TrendError, TrendsService


_URL_ENV = "XCLOSET_TREND_SEMANTIC_POSTGRES_URL"
_FALLBACK_URL_ENV = "XCLOSET_TEST_POSTGRES_URL"


def _database_url() -> str:
    raw = (
        os.environ.get(_URL_ENV, "").strip()
        or os.environ.get(_FALLBACK_URL_ENV, "").strip()
    )
    if not raw:
        pytest.skip(f"set {_URL_ENV} or {_FALLBACK_URL_ENV} to run semantic PostgreSQL acceptance")
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw.removeprefix("postgres://")
    url = make_url(raw)
    if url.drivername not in {"postgresql", "postgresql+psycopg2", "postgresql+psycopg"}:
        pytest.fail("semantic acceptance requires PostgreSQL", pytrace=False)
    return raw


@pytest.fixture(scope="module")
def database() -> Database:
    db = Database(_database_url())
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def users(database: Database) -> tuple[str, str]:
    suffix = uuid4().hex
    owner = f"semantic_owner_{suffix}"
    other = f"semantic_other_{suffix}"
    yield owner, other
    with database.session() as session:
        session.execute(delete(TrendCaseRow).where(TrendCaseRow.user_id.in_((owner, other))))


@pytest.fixture(scope="module")
def clip_text() -> LocalClipTextEmbedder:
    return LocalClipTextEmbedder(device="cpu")


def _case(case_id: str, *, scene: str | None, season: str | None, summary: str) -> TrendCase:
    return TrendCase(
        case_id=case_id,
        image_url=f"https://example.invalid/semantic/{case_id}.jpg",
        source_url=f"https://example.invalid/semantic/{case_id}",
        summary=summary,
        style="minimal",
        scene=scene,
        season=season,
        tags=["minimal", season or "untagged"],
    )


def test_pgvector_migration_is_present(database: Database) -> None:
    with database.engine.connect() as connection:
        assert connection.scalar(text("select 1 from pg_extension where extname = 'vector'")) == 1
        assert connection.scalar(
            text(
                "select udt_name from information_schema.columns "
                "where table_name = 'trend_cases' and column_name = 'embedding'"
            )
        ) == "vector"
        assert connection.scalar(
            text(
                "select character_maximum_length from information_schema.columns "
                "where table_name = 'trend_cases' and column_name = 'embedding_model'"
            )
        ) == 128


def test_default_filter_is_preserved_and_clip_identifier_is_explicit(
    database: Database,
    users: tuple[str, str],
    clip_text: LocalClipTextEmbedder,
) -> None:
    owner, _ = users
    assert Settings(_env_file=None).trend_search_backend == "filter"

    repository = SqlTrendRepository(database)
    exact = _case("filter_exact", scene="casual", season="summer", summary="linen casual outfit")
    untyped = _case("filter_untyped", scene=None, season=None, summary="untyped outfit")
    assert asyncio.run(repository.insert_new(owner, [exact, untyped])) == [exact, untyped]
    assert [item.case_id for item in asyncio.run(repository.search(owner, "casual", "summer", 5))] == [
        exact.case_id,
        untyped.case_id,
    ]
    with database.session() as session:
        rows = session.scalars(select(TrendCaseRow).where(TrendCaseRow.user_id == owner)).all()
        assert all(row.embedding is None and row.embedding_model is None for row in rows)

    assert clip_text.model == f"clip-text:{CLIP_MODEL}@{CLIP_REVISION}"
    assert clip_text.dimension == 512


def test_real_clip_backfills_legacy_rows_and_keeps_users_isolated(
    database: Database,
    users: tuple[str, str],
    clip_text: LocalClipTextEmbedder,
) -> None:
    owner, other = users
    legacy = _case(
        "legacy_case",
        scene="casual",
        season="summer",
        summary="light linen layers for a quiet summer weekend",
    )
    missing = _case(
        "missing_case",
        scene=None,
        season=None,
        summary="minimal neutral outfit for a warm day",
    )
    foreign = _case(
        "foreign_case",
        scene="casual",
        season="summer",
        summary="business tailoring for an office day",
    )
    repository = SqlTrendRepository(database)
    assert asyncio.run(repository.insert_new(owner, [legacy, missing])) == [legacy, missing]
    assert asyncio.run(repository.insert_new(other, [foreign])) == [foreign]

    old_vector = asyncio.run(clip_text.embed_text("legacy cached vector"))
    with database.session() as session:
        session.execute(
            update(TrendCaseRow)
            .where(TrendCaseRow.user_id == owner, TrendCaseRow.case_id == legacy.case_id)
            .values(embedding=old_vector, embedding_model="clip-text:legacy-model")
        )

    runtime = _runtime(CLIP_MODEL, "cpu")
    runtime.tokenizer = None
    semantic = SqlTrendRepository(database, text_embedder=clip_text)
    results = asyncio.run(semantic.search(owner, "casual", "summer", 10))
    assert {item.case_id for item in results} == {legacy.case_id, missing.case_id}

    with database.session() as session:
        owner_rows = session.scalars(select(TrendCaseRow).where(TrendCaseRow.user_id == owner)).all()
        foreign_row = session.scalar(
            select(TrendCaseRow).where(
                TrendCaseRow.user_id == other,
                TrendCaseRow.case_id == foreign.case_id,
            )
        )
        assert all(row.embedding_model == clip_text.model for row in owner_rows)
        assert all(row.embedding is not None and len(row.embedding) == 512 for row in owner_rows)
        assert foreign_row.embedding is None and foreign_row.embedding_model is None

    foreign_results = asyncio.run(semantic.search(other, "casual", "summer", 10))
    assert [item.case_id for item in foreign_results] == [foreign.case_id]


def test_valid_input_and_embedding_failure_are_reported(database: Database, users: tuple[str, str]) -> None:
    owner, _ = users
    repository = SqlTrendRepository(database)
    service = TrendsService(repository=repository)
    with pytest.raises(TrendError, match="scene"):
        asyncio.run(service.search("unknown", "summer", user_id=owner))
    with pytest.raises(TrendError, match="season"):
        asyncio.run(service.search("casual", "monsoon", user_id=owner))
    with pytest.raises(TrendError, match="limit"):
        asyncio.run(service.search("casual", "summer", 0, user_id=owner))

    case = _case("broken_embedding", scene="casual", season="summer", summary="should fail")
    assert asyncio.run(repository.insert_new(owner, [case])) == [case]

    class BrokenEmbedder:
        model = "clip-text:broken"

        async def embed_text(self, _text: str) -> list[float]:
            raise EmbeddingUnavailable("embedding unavailable")

    failing = SqlTrendRepository(database, text_embedder=BrokenEmbedder())
    with pytest.raises(EmbeddingUnavailable, match="embedding unavailable"):
        asyncio.run(failing.search(owner, "casual", "summer", 5))


def test_semantic_search_rejects_sqlite_backend(tmp_path) -> None:
    database = Database(f"sqlite:///{(tmp_path / 'trend.db').as_posix()}")
    database.create_all()
    try:
        repository = SqlTrendRepository(database, text_embedder=LocalClipTextEmbedder())
        with pytest.raises(ValueError, match="PostgreSQL"):
            asyncio.run(repository.search("owner", "casual", "summer", 3))
    finally:
        database.dispose()


def test_real_text_vector_is_unit_normalized(clip_text: LocalClipTextEmbedder) -> None:
    values = asyncio.run(clip_text.embed_text("minimal summer casual outfit"))
    assert len(values) == 512
    assert all(math.isfinite(value) for value in values)
    assert math.isclose(math.sqrt(sum(value * value for value in values)), 1.0, abs_tol=1e-6)
