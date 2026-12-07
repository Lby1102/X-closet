"""PR #5（cb1d5ee）接入的最小回归用例 —— 评审用，放在评审分支，不进 PR #5。

这里每条用例对应一个「当前提交上可独立复现」的问题；断言写的是**期望行为**
（03/04 契约），因此在 cb1d5ee 上应失败，修复后应通过。

对应问题（文件位置见每条 docstring）：
    1. 反馈未填 style_tags → 记忆任务成功但 learned_weights 恒为空
       app/hezisen/feedback.py + app/integration/sql_storage.py:SqlFeedbackSource
    2. 反馈落库与 memory Job 分属两个事务（03 要求同一事务）
       app/hezisen/feedback.py:41-58 + app/guozijun/jobs.py:_create_or_reuse
    3. SqlProfileStore.commit 的版本检查不是原子条件更新，跨实例并发会静默覆盖
       app/integration/sql_storage.py:207-238
    4. 趋势采集调用 add_collected，但注入的 SqlInspirationsAdapter 没有该方法
       app/api/legacy_bridge.py:69 + app/integration/sql_storage.py:133-141
    5. SQL 共享 Tags.category（Category 枚举）被 str() 后写进向量索引键，
       换品类 PATCH / ensure_indexed 懒补建后按品类检索召回不到
       app/liuboyuan/wardrobe.py:416-436 + app/liuboyuan/wardrobe.py:196-232
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from sqlalchemy import select

from app.core.db import Database
from app.db.models import FeedbackRow, GarmentRow, InspirationRow, JobRow, ProfileRow
from app.integration.sql_storage import SqlProfileStore
from app.liuboyuan.memory import MemoryState
from app.main import create_app
from tests import support


# --------------------------------------------------------------------------- #
# 公共
# --------------------------------------------------------------------------- #
def _run(coro):
    return asyncio.run(coro)


def _saved_outfit(client, key: str) -> dict:
    """跑一次推荐，返回落库后的 outfit 行（含 garment_ids）。"""
    job = support.wait_job(
        client,
        support.submit(
            client,
            "/api/v1/recommendations",
            {"city": "上海", "date": "2026-12-10", "scene": "commute"},
            key=key,
        ).json()["data"]["job_id"],
    )
    assert job["status"] == "succeeded", job
    rec = client.get(
        f"/api/v1/recommendations/{job['result']['recommendation_id']}",
        headers=support.headers(),
    ).json()["data"]
    return rec["outfits"][0]


def _garment_tags(client, garment_id: str) -> dict:
    items = client.get("/api/v1/garments", headers=support.headers()).json()["data"]["items"]
    return next(item["tags"] for item in items if item["garment_id"] == garment_id)


# --------------------------------------------------------------------------- #
# 1. 反馈 style_tags → learned_weights
# --------------------------------------------------------------------------- #
def test_feedback_style_tags_reach_learned_weights():
    """反馈应把 outfit 单品的 style_tags 带给 memory.update，权重非空。"""
    with support.app_client() as (client, app):
        support.seed_wardrobe(client)  # 每件都带 style_tags=["style0"/"style1"]
        services = app.state.services
        outfit = _saved_outfit(client, "reg-fb-rec")
        expected_tags = {
            tag
            for garment_id in outfit["garment_ids"]
            for tag in _garment_tags(client, garment_id)["style_tags"]
        }
        assert expected_tags, "造数应带 style_tags"

        created = support.submit(
            client,
            "/api/v1/feedback",
            {"outfit_id": outfit["outfit_id"], "action": "like"},
            key="reg-fb-1",
        ).json()["data"]
        memory_job = support.wait_job(client, created["memory_job_id"])
        assert memory_job["status"] == "succeeded", memory_job

        with services.db.session() as session:
            feedback = session.get(FeedbackRow, created["feedback_id"])
            profile = session.get(ProfileRow, support.USER)
            stored_tags = list(feedback.style_tags or []) if feedback is not None else []
            weights = dict(profile.learned_weights or {}) if profile is not None else {}

        assert stored_tags, "feedbacks.style_tags 应写入（供 memory 计权）"
        assert weights, "记忆任务成功后 learned_weights 不应为空"
        assert set(weights) & expected_tags, (weights, expected_tags)


# --------------------------------------------------------------------------- #
# 2. 反馈落库与 memory Job 同一事务
# --------------------------------------------------------------------------- #
def test_feedback_and_memory_job_are_atomic(monkeypatch):
    """03：同一事务保存 Feedback 与记忆 Job；Job 建不成时不应留下反馈行。"""
    with support.app_client() as (client, app):
        support.seed_wardrobe(client)
        services = app.state.services
        outfit = _saved_outfit(client, "reg-atomic-rec")

        async def boom(*args, **kwargs):
            raise RuntimeError("模拟 Job 创建失败（DB 抖动 / 未注册 handler）")

        monkeypatch.setattr(services.jobs, "submit", boom)
        with pytest.raises(Exception):
            client.post(
                "/api/v1/feedback",
                headers=support.headers(**{"Idempotency-Key": "reg-atomic-fb"}),
                json={"outfit_id": outfit["outfit_id"], "action": "like"},
            )
        monkeypatch.undo()

        with services.db.session() as session:
            feedbacks = session.scalars(select(FeedbackRow)).all()
            jobs = session.scalars(select(JobRow).where(JobRow.type == "memory_update")).all()
        assert not feedbacks, "Job 创建失败却留下了反馈行（两个事务）"
        assert not jobs


# --------------------------------------------------------------------------- #
# 3. SqlProfileStore.commit 跨实例并发
# --------------------------------------------------------------------------- #
def test_profile_commit_rejects_cross_instance_concurrent_overwrite():
    """两个实例都读到 v0 后提交，只应有一个成功，另一个 StoreConflict。"""
    import tempfile
    from pathlib import Path

    db_dir = Path(tempfile.mkdtemp(prefix="xcloset_cas_"))
    url = f"sqlite:///{(db_dir / 'profile_cas.db').as_posix()}"
    db_a, db_b = Database(url), Database(url)
    db_a.create_all()
    store_a, store_b = SqlProfileStore(db_a), SqlProfileStore(db_b)
    user = "u_cas"
    with db_a.session() as session:
        session.add(
            ProfileRow(
                user_id=user,
                version=0,
                explicit={},
                learned_weights={},
                applied_feedback_ids=[],
            )
        )

    barrier = threading.Barrier(2, timeout=15)
    outcomes: dict[str, str] = {}

    def wrap_session(database: Database):
        original = database.session

        class BarrierSession:
            def __init__(self, real):
                self._real = real

            def get(self, *args, **kwargs):
                result = self._real.get(*args, **kwargs)
                barrier.wait()
                return result

            def __getattr__(self, name):
                return getattr(self._real, name)

        def session():
            from contextlib import contextmanager

            @contextmanager
            def _ctx():
                with original() as real:
                    yield BarrierSession(real)

            return _ctx()

        return session

    original_a, original_b = db_a.session, db_b.session
    db_a.session = wrap_session(db_a)
    db_b.session = wrap_session(db_b)

    state_a = MemoryState(version=1, learned_weights={"minimal": 1.0}, applied_feedback_ids=["fb_a"])
    state_b = MemoryState(version=1, learned_weights={"business": 2.0}, applied_feedback_ids=["fb_b"])

    def worker(tag: str, store: SqlProfileStore, state: MemoryState) -> None:
        try:
            _run(store.commit(user, state, 0))
            outcomes[tag] = "committed"
        except Exception as exc:  # noqa: BLE001
            outcomes[tag] = type(exc).__name__

    threads = [
        threading.Thread(target=worker, args=("A", store_a, state_a)),
        threading.Thread(target=worker, args=("B", store_b, state_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    db_a.session, db_b.session = original_a, original_b
    with db_a.session() as session:
        row = session.get(ProfileRow, user)
        final_version = int(row.version) if row is not None else None
    db_a.dispose()
    db_b.dispose()
    import shutil

    shutil.rmtree(db_dir, ignore_errors=True)

    assert sorted(outcomes.values()) == ["StoreConflict", "committed"], outcomes
    assert final_version == 1, (final_version, outcomes)


# --------------------------------------------------------------------------- #
# 4. 趋势采集写入 SQL 喜好图
# --------------------------------------------------------------------------- #
def test_trend_collection_persists_inspiration_rows():
    """inspiration_collection 应把采集结果写进 SQL inspirations 表，而不是只记 warning。"""
    from app.liuboyuan.trends import FetchedPage, parse_page

    html = (
        "<html><head><title>Minimal spring trends</title></head><body>"
        "<p>minimal clean spring commuting outfit ideas</p>"
        "<img src='https://example.com/look-1.jpg'/>"
        "</body></html>"
    )

    class FakeFetcher:
        async def fetch(self, url: str) -> FetchedPage:
            return parse_page(url, html)

    with support.app_client() as (client, app):
        services = app.state.services
        services.trends._fetcher = FakeFetcher()
        services.trends._sources = ["https://example.com/trends-feed"]

        job = support.wait_job(
            client,
            support.submit(
                client,
                "/api/v1/inspirations:collect",
                {"style": "minimal", "season": "spring"},
                key="reg-collect-1",
            ).json()["data"]["job_id"],
        )
        assert job["status"] == "succeeded", job
        assert (job.get("result") or {}).get("added_count", 0) > 0, job
        assert "INSPIRATION_WRITE_FAILED" not in " ".join(job.get("warnings") or []), job

        with services.db.session() as session:
            rows = session.scalars(select(InspirationRow)).all()
        assert rows, "采集结果没有写进 SQL inspirations 表"
        listed = client.get("/api/v1/inspirations", headers=support.headers()).json()["data"]["items"]
        assert listed, "GET /inspirations 读不到采集结果"


# --------------------------------------------------------------------------- #
# 5. 共享 Tags.category 与向量索引 / 按品类检索兼容
# --------------------------------------------------------------------------- #
def _seed_categories(client) -> dict[str, list[str]]:
    ids: dict[str, list[str]] = {"top": [], "bottom": [], "shoes": []}
    for category, colors in (
        ("top", ["white", "black"]),
        ("bottom", ["navy", "beige"]),
        ("shoes", ["white", "black"]),
    ):
        for color in colors:
            ids[category].append(
                support.add_garment(client, support.upload_id(client), category=category, color=color)
            )
    return ids


def test_patched_category_is_searchable_by_another_instance():
    """PATCH 换品类后，另一个服务实例的以图搜衣应能召回该单品（按最新品类）。"""
    import shutil
    import tempfile
    from pathlib import Path

    from fastapi.testclient import TestClient

    from app.core.config import Settings

    tmp = Path(tempfile.mkdtemp(prefix="xcloset_inst_"))
    settings = Settings(
        job_backend="inline",
        weather_fixtures="hot",
        database_url=f"sqlite:///{(tmp / 'instance.db').as_posix()}",
        media_root=str(tmp / "uploads"),
        preset_users="u_1,u_2",
    )
    app_a = create_app(settings, start_worker=False)
    app_b = create_app(settings, start_worker=False)

    try:
        with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
            ids = _seed_categories(client_a)
            patch_target = ids["top"][0]
            reference_image = support.upload_id(client_a)

            resp = client_a.patch(
                f"/api/v1/garments/{patch_target}",
                headers=support.headers(),
                json={
                    "tags": {
                        "category": "bottom",
                        "color": "white",
                        "warmth": "light",
                        "style_tags": [],
                    }
                },
            )
            assert resp.status_code == 200, resp.text

            # 另一个实例的 SQL 查询能看到最新品类（当前实现即可通过）
            assert patch_target in [
                item["garment_id"]
                for item in client_b.get(
                    "/api/v1/garments?category=bottom", headers=support.headers()
                ).json()["data"]["items"]
            ]

            # 另一个实例的检索（新实例向量库为空 → ensure_indexed 懒补建）应能召回
            candidates, warnings = _run(
                app_b.state.services.closet.search_with_warnings(support.USER, reference_image, 10)
            )
            got = {item.garment_id for item in candidates}
            assert patch_target in got, {
                "got": got,
                "warnings": warnings,
                "patch_target": patch_target,
            }
    finally:
        app_a.state.services.close()
        app_b.state.services.close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_vector_index_keys_use_sql_category_value():
    """ensure_indexed 从 SQL 重建向量时，索引键应是 "top" 而不是 "Category.top"。"""
    import tempfile
    from pathlib import Path

    from fastapi.testclient import TestClient

    from app.core.config import Settings

    tmp = Path(tempfile.mkdtemp(prefix="xcloset_vec_"))
    settings = Settings(
        job_backend="inline",
        weather_fixtures="hot",
        database_url=f"sqlite:///{(tmp / 'vec.db').as_posix()}",
        media_root=str(tmp / "uploads"),
        preset_users="u_1,u_2",
    )
    app_a = create_app(settings, start_worker=False)
    app_b = create_app(settings, start_worker=False)
    try:
        with TestClient(app_a) as client_a:
            garment_id = support.add_garment(
                client_a, support.upload_id(client_a), category="top", color="white"
            )
        with TestClient(app_b) as _client_b:
            services_b = app_b.state.services
            _run(services_b.wardrobe.ensure_indexed(support.USER))
            scored = _run(
                services_b.wardrobe.vectors.search_garments(
                    support.USER,
                    category="top",
                    vector=[1.0] * 512,
                    limit=10,
                )
            )
        assert [item[0] for item in scored] == [garment_id], {
            "scored": scored,
            "garment_id": garment_id,
        }
    finally:
        app_a.state.services.close()
        app_b.state.services.close()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_existing_stale_index_reconciles_after_other_instance_patches_category():
    """B 已有旧品类索引，A 再改品类，B 检索时必须先与 SQL 最新品类对账。

    与 ``test_patched_category_is_searchable_by_another_instance``（B 索引为空）
    互补：这里 B 的向量索引是**改品类之前**建立的，覆盖「已有索引也要和 SQL 一致、
    旧品类残留不能占召回名额」的场景。
    """
    import shutil
    import tempfile
    from pathlib import Path

    from fastapi.testclient import TestClient

    from app.core.config import Settings

    tmp = Path(tempfile.mkdtemp(prefix="xcloset_stale_"))
    settings = Settings(
        job_backend="inline",
        weather_fixtures="hot",
        database_url=f"sqlite:///{(tmp / 'stale.db').as_posix()}",
        media_root=str(tmp / "uploads"),
        preset_users="u_1,u_2",
    )
    app_a = create_app(settings, start_worker=False)
    app_b = create_app(settings, start_worker=False)
    try:
        with TestClient(app_a) as client_a, TestClient(app_b) as _client_b:
            ids = _seed_categories(client_a)
            moved = ids["top"][0]
            reference_image = support.upload_id(client_a)
            services_b = app_b.state.services

            # 1) B 先按“旧品类”建立索引（另一个实例此前已检索过）
            _run(services_b.wardrobe.ensure_indexed(support.USER))
            before = _run(
                services_b.wardrobe.vectors.indexed_categories(support.USER)
            )
            assert before.get(moved) == "top", before

            # 2) A 修改品类（SQL 里的最新值）
            resp = client_a.patch(
                f"/api/v1/garments/{moved}",
                headers=support.headers(),
                json={
                    "tags": {
                        "category": "bottom",
                        "color": "white",
                        "warmth": "light",
                        "style_tags": [],
                    }
                },
            )
            assert resp.status_code == 200, resp.text
            remaining_tops = set(ids["top"][1:])

            # 3) B 随后检索：先对账、再按 SQL 最新品类召回
            candidates, warnings = _run(
                services_b.closet.search_with_warnings(
                    support.USER, reference_image, 10
                )
            )
            got = [item.garment_id for item in candidates]
            assert warnings == [], warnings
            assert moved in got, (got, warnings)
            assert got.count(moved) == 1, got

            # 4) B 的索引已与 SQL 最新品类一致：旧品类下不再有残留
            categories = _run(
                services_b.wardrobe.vectors.indexed_categories(support.USER)
            )
            assert categories[moved] == "bottom", categories
            vector = [1.0] * 512
            top_hits = {
                garment_id
                for garment_id, _score in _run(
                    services_b.wardrobe.vectors.search_garments(
                        support.USER, category="top", vector=vector, limit=10
                    )
                )
            }
            bottom_hits = {
                garment_id
                for garment_id, _score in _run(
                    services_b.wardrobe.vectors.search_garments(
                        support.USER, category="bottom", vector=vector, limit=10
                    )
                )
            }
            assert moved not in top_hits, (top_hits, categories)
            assert moved in bottom_hits, (bottom_hits, categories)
            # 旧品类候选不挤占 top 的召回名额：top 索引只剩真实的 top
            assert top_hits == remaining_tops, (top_hits, remaining_tops)
    finally:
        app_a.state.services.close()
        app_b.state.services.close()
        shutil.rmtree(tmp, ignore_errors=True)
