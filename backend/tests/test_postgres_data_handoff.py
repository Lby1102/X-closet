"""Opt-in PostgreSQL acceptance for Liu's data handoff (no pgvector required).

Set XCLOSET_TEST_POSTGRES_URL to a disposable PostgreSQL server with CREATEDB
privileges, then run: python -m pytest -q tests/test_postgres_data_handoff.py
The DSN is never used as the application database.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from queue import Empty, Queue
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.db import Database
from app.db import repositories as repo
from app.db.models import FeedbackRow, IdempotencyRow, InspirationRow, JobRow, ProfileRow, TrendCaseRow
from app.integration.sql_storage import SqlFeedbackSource, SqlInspirationsAdapter, SqlProfileStore
from app.liuboyuan.memory import MemoryState, StoreConflict
from app.liuboyuan.trends import HeuristicStyleExtractor, parse_page
from app.shared.models import Tags

URL_ENV = "XCLOSET_TEST_POSTGRES_URL"
BACKEND = Path(__file__).resolve().parents[1]


@contextmanager
def _safe_errors(stage):
    try:
        yield
    except AssertionError:
        raise  # Assertions compare only synthetic data and non-secret status fields.
    except Exception as exc:
        raise pytest.fail.Exception(
            f"{stage}: {type(exc).__name__} (details withheld)", pytrace=False
        ) from None


def _safe_test(test):
    @wraps(test)
    def run(*args, **kwargs):
        with _safe_errors(test.__name__):
            test(*args, **kwargs)

    return run


@pytest.fixture(scope="module")
def postgres_url():
    raw = os.environ.get(URL_ENV, "").strip()
    if not raw:
        pytest.skip(f"set {URL_ENV} to opt in to real PostgreSQL acceptance")

    name = f"xcloset_handoff_{uuid4().hex}"
    with _safe_errors("invalid PostgreSQL URL"):
        if raw.startswith("postgres://"):
            raw = "postgresql://" + raw.removeprefix("postgres://")
        url = make_url(raw)
    if url.drivername not in {"postgresql", "postgresql+psycopg2", "postgresql+psycopg"}:
        pytest.fail(f"{URL_ENV} must point to PostgreSQL", pytrace=False)
    # Do not accept libpq overrides (such as dbname/service) of the generated database.
    allowed = {"sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout"}
    if set(url.query) - allowed:
        pytest.fail(f"{URL_ENV} contains unsupported connection options", pytrace=False)
    admin = url.set(database="postgres").update_query_dict({"connect_timeout": "5"})
    target = admin.set(database=name)
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # DB/HTTP exception traces can include credentials.
    engine = None
    try:
        with _safe_errors("initialize maintenance connection"):
            engine = create_engine(admin, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        with _safe_errors("create isolated PostgreSQL database (requires CREATEDB)"):
            # The sole SQL identifier comes from a UUID, never the supplied URL.
            with engine.connect() as conn:
                conn.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            with _safe_errors("install isolated PostgreSQL business tables (0001 and 0003)"):
                isolated_url = target.render_as_string(hide_password=False)
                config = Config()
                config.set_main_option("script_location", (BACKEND / "alembic").as_posix())
                config.set_main_option("sqlalchemy.url", isolated_url.replace("%", "%%"))
                command.upgrade(config, "0001")
                # 0003's table DDL is independent of 0002's vector extension. Reuse
                # it here without stamping head or claiming to check the full chain.
                trend_migration = ScriptDirectory.from_config(config).get_revision("0003")
                migration_engine = create_engine(target, poolclass=NullPool)
                try:
                    with migration_engine.begin() as conn:
                        with Operations.context(MigrationContext.configure(conn)):
                            trend_migration.module.upgrade()
                finally:
                    migration_engine.dispose()
            yield isolated_url
        finally:
            with _safe_errors("drop this run's isolated PostgreSQL database"):
                with engine.connect() as conn:
                    conn.exec_driver_sql(f'DROP DATABASE "{name}"')
    finally:
        if engine is not None:
            engine.dispose()
        logging.disable(previous_logging)


@pytest.fixture
def users():
    suffix = uuid4().hex
    return f"handoff_owner_{suffix}", f"handoff_other_{suffix}"


@pytest.fixture
def app_client(postgres_url, tmp_path, users, monkeypatch):
    @contextmanager
    def open_client():
        settings = Settings(
            _env_file=None,
            database_url=postgres_url,
            media_root=str(tmp_path),
            preset_users=",".join(users),
            job_backend="inline",
            weather_fixtures="hot",
            review_backend="sql",
            redis_url="",
            sql_echo=False,
        )
        # app.main creates a default app on first import; keep that app isolated too.
        if "app.main" not in sys.modules:
            with monkeypatch.context() as env:
                env.setenv("XCLOSET_DATABASE_URL", postgres_url)
                env.setenv("XCLOSET_MEDIA_ROOT", str(tmp_path))
                env.setenv("XCLOSET_JOB_BACKEND", "inline")
                env.setenv("XCLOSET_SQL_ECHO", "false")
                get_settings.cache_clear()
                try:
                    from app.main import create_app
                finally:
                    get_settings.cache_clear()
        else:
            from app.main import create_app

        app = create_app(settings, start_worker=False)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                yield client, app.state.services
        finally:
            app.state.services.close()

    return open_client


def _headers(user, key=None):
    headers = {"X-User-Id": user}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _data(response, status):
    assert response.status_code == status, "unexpected acceptance HTTP status"
    return response.json()["data"]


def _job(client, user, job_id):
    deadline = monotonic() + 10
    while True:
        job = _data(client.get(f"/api/v1/jobs/{job_id}", headers=_headers(user)), 200)
        status = job["status"]
        if status not in {"queued", "running"} or monotonic() >= deadline:
            assert status == "succeeded", "acceptance job did not succeed"
            return job["result"]
        sleep(0.025)


def _outfit(db, user):
    # Seed a synthetic outfit directly; acceptance here does not test clothing vectors.
    garment = repo.create_garment(
        db, user, "handoff_image", "https://example.invalid/garment.jpg",
        Tags(category="top", color="white", style_tags=["minimal", "red"]),
    )
    return repo.save_recommendation(db, user, [([garment.garment_id], "handoff")]).outfits[0].outfit_id


def _post_feedback(client, user, key, outfit_id):
    return client.post(
        "/api/v1/feedback", headers=_headers(user, key),
        json={"outfit_id": outfit_id, "action": "like"},
    )


def _feedback_counts(db, user):
    with db.session() as session:
        return (
            session.scalar(select(func.count()).select_from(FeedbackRow).filter_by(user_id=user)),
            session.scalar(select(func.count()).select_from(JobRow).filter_by(user_id=user, type="memory_update")),
            session.scalar(select(func.count()).select_from(IdempotencyRow).filter_by(user_id=user, path="/api/v1/feedback#memory")),
        )


@_safe_test
def test_feedback_idempotency_preferences_and_profile_survive_app_restart(app_client, users):
    owner, other = users
    preferences = {"liked_styles": ["minimal"], "avoid_tags": ["red"]}
    with app_client() as (client, services):
        assert services.handlers["memory_update"] == "liuboyuan"
        assert _data(client.put("/api/v1/preferences", headers=_headers(owner), json=preferences), 200) == preferences
        outfit_id = _outfit(services.db, owner)
        assert _post_feedback(client, other, "feedback", outfit_id).status_code == 404
        created = _data(_post_feedback(client, owner, "feedback", outfit_id), 201)
        result = _job(client, owner, created["memory_job_id"])
        assert result["profile_version"] == 1
        assert _data(_post_feedback(client, owner, "feedback", outfit_id), 201) == created
        assert _feedback_counts(services.db, owner) == (1, 1, 1)
        assert _feedback_counts(services.db, other) == (0, 0, 0)
        with services.db.session() as session:
            feedback = session.get(FeedbackRow, created["feedback_id"])
            job = session.get(JobRow, created["memory_job_id"])
            key = session.scalar(select(IdempotencyRow).filter_by(user_id=owner, key="feedback::memory"))
            assert feedback.user_id == owner and feedback.outfit_id == outfit_id
            assert set(feedback.style_tags) == {"minimal", "red"}
            assert job.user_id == owner and job.type == "memory_update" and job.status == "succeeded"
            assert job.params == {"feedback_id": created["feedback_id"], "outfit_id": outfit_id}
            assert key.job_id == job.job_id

    # A fresh service instance must recover from SQL, not from an in-memory cache.
    with app_client() as (client, services):
        assert _data(client.get("/api/v1/preferences", headers=_headers(owner)), 200) == preferences
        assert _data(client.get("/api/v1/preferences", headers=_headers(other)), 200) == {"liked_styles": [], "avoid_tags": []}
        weights = {"minimal": 1.0, "red": 0.0}
        profile = asyncio.run(services.memory.get(owner))
        assert profile.version == 1 and profile.learned_weights == weights
        assert profile.explicit.model_dump() == preferences
        other_profile = asyncio.run(services.memory.get(other))
        assert other_profile.version == 0 and other_profile.learned_weights == {}
        assert client.get(f"/api/v1/jobs/{created['memory_job_id']}", headers=_headers(other)).status_code == 404
        assert asyncio.run(SqlFeedbackSource(services.db).get(other, created["feedback_id"])) is None
        with services.db.session() as session:
            row = session.get(ProfileRow, owner)
            assert row.explicit == preferences and row.learned_weights == weights
            assert row.version == 1 and row.applied_feedback_ids == [created["feedback_id"]]
            assert session.get(ProfileRow, other) is None


@_safe_test
def test_feedback_job_and_idempotency_rollback_then_retry(app_client, users, monkeypatch):
    owner, _ = users
    with app_client() as (client, services):
        outfit_id = _outfit(services.db, owner)
        submit = services.jobs.submit
        seen = []

        async def fail_after_insert(**kwargs):
            job = await submit(**kwargs)
            session = kwargs["session"]
            feedback_id = kwargs["params"]["feedback_id"]
            assert session.get(FeedbackRow, feedback_id) is not None
            assert session.get(JobRow, job.job_id) is not None
            assert session.scalar(select(IdempotencyRow.id).filter_by(job_id=job.job_id)) is not None
            seen.append((feedback_id, job.job_id))
            raise RuntimeError("injected after feedback, job and key were flushed")

        with monkeypatch.context() as patch:
            patch.setattr(services.jobs, "submit", fail_after_insert)
            failed = _post_feedback(client, owner, "rollback", outfit_id)
        assert failed.status_code == 500 and len(seen) == 1
        assert _feedback_counts(services.db, owner) == (0, 0, 0)
        with services.db.session() as session:
            assert session.get(ProfileRow, owner) is None

        created = _data(_post_feedback(client, owner, "rollback", outfit_id), 201)
        assert created["feedback_id"] != seen[0][0] and created["memory_job_id"] != seen[0][1]
        _job(client, owner, created["memory_job_id"])
        assert _feedback_counts(services.db, owner) == (1, 1, 1)


@_safe_test
def test_profile_cas_observes_two_competing_postgres_transactions(postgres_url, users):
    owner, _ = users
    dbs = {name: Database(postgres_url) for name in ("a", "b")}
    stores = {name: SqlProfileStore(db) for name, db in dbs.items()}
    candidates = {
        "a": MemoryState(version=1, learned_weights={"minimal": 1.0}, applied_feedback_ids=["fb_a"]),
        "b": MemoryState(version=1, learned_weights={"business": 2.0}, applied_feedback_ids=["fb_b"]),
    }
    barrier = Barrier(2, timeout=6)
    release_commit = Event()
    winners = Queue()
    pids = {}

    def observe_update(name, engine):
        @event.listens_for(engine, "before_cursor_execute")
        def before(conn, _cursor, sql, _params, _ctx, _many):
            if sql.startswith("UPDATE profiles "):
                conn.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
                pids[name] = conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
                barrier.wait()

        @event.listens_for(engine, "after_cursor_execute")
        def after(_conn, cursor, sql, _params, _ctx, _many):
            if sql.startswith("UPDATE profiles ") and cursor.rowcount == 1:
                winners.put(name)
                assert release_commit.wait(12), "observer did not release the winning transaction"

    def attempt(name):
        try:
            return asyncio.run(stores[name].commit(owner, candidates[name], expected_version=0))
        except StoreConflict:
            return None

    try:
        repo.put_preferences(dbs["a"], owner, ["minimal"], ["red"])
        for name, db in dbs.items():
            assert asyncio.run(stores[name].load(owner)).version == 0
            observe_update(name, db.engine)
        with ThreadPoolExecutor(max_workers=2) as threads:
            tasks = {name: threads.submit(attempt, name) for name in dbs}
            try:
                try:
                    winner = winners.get(timeout=8)
                except Empty:
                    for task in tasks.values():
                        if task.done():
                            task.result()
                    pytest.fail("neither CAS transaction reached a successful UPDATE", pytrace=False)
                loser = "b" if winner == "a" else "a"
                assert pids[winner] != pids[loser], "CAS writers used the same PostgreSQL connection"
                deadline = monotonic() + 5
                # A third connection observes the real PG lock; the winner cannot commit yet.
                with dbs["a"].engine.connect() as observer:
                    while not observer.scalar(
                        text("SELECT :winner = ANY(pg_blocking_pids(:loser))"),
                        {"winner": pids[winner], "loser": pids[loser]},
                    ):
                        assert monotonic() < deadline, "PostgreSQL never observed competing CAS writes"
                        sleep(0.025)
            finally:
                release_commit.set()
                barrier.abort()
            assert tasks[winner].result(timeout=16) == candidates[winner]
            assert tasks[loser].result(timeout=16) is None, "stale write should raise StoreConflict"
        assert asyncio.run(stores[loser].load(owner)) == candidates[winner]
        with dbs["a"].session() as session:
            assert session.get(ProfileRow, owner).explicit == {"liked_styles": ["minimal"], "avoid_tags": ["red"]}
    finally:
        for db in dbs.values():
            db.dispose()


@_safe_test
def test_trends_write_to_postgres_and_dedupe_by_image_across_app_instances(app_client, users):
    owner, other = users
    image = "https://example.invalid/look.jpg"
    source = "https://example.invalid/trends"

    class Fetcher:
        async def fetch(self, url):
            return parse_page(url, f"<title>Minimal spring trends</title><p>minimal clean spring commuting outfit</p><img src='{image}'>")

    def collect(client, services, user, key, feed):
        assert services.handlers["inspiration_collection"] == "liuboyuan"
        services.trends._fetcher = Fetcher()
        services.trends._extractor = HeuristicStyleExtractor()
        services.trends._sources = [feed]
        created = _data(client.post(
            "/api/v1/inspirations:collect", headers=_headers(user, key),
            json={"style": "minimal", "season": "spring"},
        ), 202)
        return _job(client, user, created["job_id"])

    def listed(client, user):
        return _data(client.get("/api/v1/inspirations", headers=_headers(user)), 200)["items"]

    with app_client() as (client, services):
        assert collect(client, services, owner, "first", source)["added_count"] == 1
        assert listed(client, other) == []

    with app_client() as (client, services):
        # Fresh app: same source is deduped by SQL; a new feed adds another trend
        # case but must not duplicate the inspiration with the same image URL.
        assert collect(client, services, owner, "repeat", source)["added_count"] == 0
        new_source = f"{source}/new"
        assert collect(client, services, owner, "new-feed", new_source)["added_count"] == 1
        with services.db.session() as session:
            cases = session.scalars(select(TrendCaseRow).filter_by(user_id=owner)).all()
            rows = session.scalars(select(InspirationRow).filter_by(user_id=owner)).all()
        assert {case.payload["source_url"] for case in cases} == {source, new_source}
        assert len(cases) == 2 and len(rows) == 1
        row = rows[0]
        assert row.image_url == image and row.source_url == source and "minimal" in row.tags
        assert [item["inspiration_id"] for item in listed(client, owner)] == [row.inspiration_id]
        adapter = SqlInspirationsAdapter(services.db)
        assert asyncio.run(adapter.recent_image_urls(owner, 3)) == [image]
        assert asyncio.run(adapter.recent_image_urls(other, 3)) == []
        assert collect(client, services, other, "new-feed", new_source)["added_count"] == 1
        assert [item["image_url"] for item in listed(client, other)] == [image]
