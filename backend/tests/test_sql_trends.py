import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.db import Database
from app.db.models import TrendCaseRow
from app.integration.sql_trends import SqlTrendRepository
from app.liuboyuan.trends import TrendCase


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_trend_cases_persist_and_keep_existing_search_rules(tmp_path, backend):
    if backend == "postgresql":
        url = os.environ.get("XCLOSET_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("requires a disposable, migrated PostgreSQL database")
    else:
        url = f"sqlite:///{(tmp_path / 'trends.db').as_posix()}"
    writer, reader = Database(url), Database(url)
    if backend == "sqlite":
        writer.create_all()
    owner, other = (f"trend_{uuid4().hex}" for _ in range(2))

    async def exercise():
        first = SqlTrendRepository(writer)
        second = SqlTrendRepository(reader)
        exact = TrendCase(case_id="exact", scene="casual", season="summer", image_url="https://example.com/a.jpg")
        untyped = TrendCase(case_id="untyped", image_url="https://example.com/b.jpg")
        wrong = TrendCase(case_id="wrong", scene="casual", season="winter", image_url="https://example.com/c.jpg")
        assert await first.insert_new(owner, [exact, untyped, wrong]) == [exact, untyped, wrong]
        assert await second.insert_new(owner, [exact.model_copy(update={"case_id": "duplicate"})]) == []
        assert await second.search(owner, "casual", "summer", 5) == [exact, untyped]
        assert await second.search(owner, "casual", "summer", 5, include_untyped=False) == [exact]
        assert await second.list_desc(other) == []
        assert await second.insert_new(other, [exact]) == [exact]

    try:
        asyncio.run(exercise())
    finally:
        with writer.session() as session:
            session.execute(delete(TrendCaseRow).where(TrendCaseRow.user_id.in_((owner, other))))
        writer.dispose()
        reader.dispose()
