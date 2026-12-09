"""联合验证剩余三项失败的回归测试（对应 PR #8 的三项修复）。

群里（刘博远 / 徐宇飞）2026-12-09 的结论：在 `feat/guozijun-unified-entry`（f697a95）上
仍剩三项公共失败，本文件把三项都钉成可复跑的用例：

    1. 反馈与 memory Job 同事务 —— Job 创建失败时反馈行必须一起回滚，不能"有反馈没任务"；
    2. 画像并发更新 —— ``SqlProfileStore.commit`` 必须是原子 CAS，两个并发提交只有一个成功；
    3. 趋势采集写库 —— 采集到的喜好图必须落到 ``inspirations`` 表，且按图片 URL 去重，
       ``GET /inspirations`` 与推荐读取的"最近三张"都能看到。

运行：
    python -m pytest tests/test_remaining_gaps.py -q
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support
from sqlalchemy import select

from app.db import repositories as repo
from app.db.models import FeedbackRow, InspirationRow, JobRow, ProfileRow
from app.integration.sql_storage import SqlInspirationsAdapter, SqlProfileStore
from app.liuboyuan.memory import MemoryState, StoreConflict

USER = support.USER


def _run(coro):
    return asyncio.run(coro)


def _make_outfit(client) -> str:
    """跑一次推荐，拿一个真实落库的 outfit_id。"""
    support.seed_wardrobe(client)
    job = support.wait_job(
        client,
        support.submit(
            client,
            "/api/v1/recommendations",
            {"city": "上海", "date": "2026-11-25", "scene": "commute"},
            key="gaps-rec",
        ).json()["data"]["job_id"],
    )
    assert job["status"] == "succeeded", job
    return job["result"]["outfits"][0]["outfit_id"]


# --------------------------------------------------------------------------- #
# ① 反馈与 memory Job 同事务
# --------------------------------------------------------------------------- #
class FeedbackMemoryTransactionTests(unittest.TestCase):
    def test_feedback_and_memory_job_are_both_persisted(self):
        with support.app_client() as (client, app):
            outfit_id = _make_outfit(client)
            response = support.submit(
                client,
                "/api/v1/feedback",
                {"outfit_id": outfit_id, "action": "like"},
                key="tx-ok-1",
            )
            self.assertEqual(response.status_code, 201, response.text)
            created = response.json()["data"]

            with app.state.db.session() as session:
                feedback = session.get(FeedbackRow, created["feedback_id"])
                job = session.get(JobRow, created["memory_job_id"])
                self.assertIsNotNone(feedback, "反馈行没落库")
                self.assertIsNotNone(job, "记忆 Job 没落库")
                self.assertEqual(job.type, "memory_update")
                self.assertEqual(job.params.get("feedback_id"), created["feedback_id"])
                self.assertEqual(job.params.get("outfit_id"), outfit_id)

    def test_job_failure_rolls_back_the_feedback_row(self):
        """Job 创建失败 → 反馈行必须一起回滚（同一事务）。"""
        with support.app_client() as (client, app):
            outfit_id = _make_outfit(client)
            jobs = app.state.services.jobs
            original = jobs.submit

            async def boom(**_kwargs):
                raise RuntimeError("job store down")

            jobs.submit = boom  # 实例属性覆盖，模拟 Job 落库失败
            try:
                with self.assertRaises(RuntimeError):
                    support.submit(
                        client,
                        "/api/v1/feedback",
                        {"outfit_id": outfit_id, "action": "dislike"},
                        key="tx-rollback-1",
                    )
            finally:
                jobs.submit = original

            with app.state.db.session() as session:
                rows = session.scalars(
                    select(FeedbackRow).where(
                        FeedbackRow.idempotency_key == "tx-rollback-1"
                    )
                ).all()
            self.assertEqual(rows, [], "反馈行没有随 Job 一起回滚")

    def test_retry_after_failure_creates_exactly_one_feedback(self):
        with support.app_client() as (client, app):
            outfit_id = _make_outfit(client)
            jobs = app.state.services.jobs
            original = jobs.submit
            calls = {"n": 0}

            async def flaky(**kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("first attempt fails")
                return await original(**kwargs)

            jobs.submit = flaky
            try:
                with self.assertRaises(RuntimeError):
                    support.submit(
                        client,
                        "/api/v1/feedback",
                        {"outfit_id": outfit_id, "action": "like"},
                        key="tx-retry-1",
                    )
                ok = support.submit(
                    client,
                    "/api/v1/feedback",
                    {"outfit_id": outfit_id, "action": "like"},
                    key="tx-retry-1",
                )
            finally:
                jobs.submit = original

            self.assertEqual(ok.status_code, 201, ok.text)
            with app.state.db.session() as session:
                rows = session.scalars(
                    select(FeedbackRow).where(
                        FeedbackRow.idempotency_key == "tx-retry-1"
                    )
                ).all()
            self.assertEqual(len(rows), 1, "重试后出现了多条反馈")


# --------------------------------------------------------------------------- #
# ② 画像并发更新（CAS）
# --------------------------------------------------------------------------- #
class ProfileCasTests(unittest.TestCase):
    def _state(self, version: int, weight: float, feedback_id: str) -> MemoryState:
        return MemoryState(
            version=version,
            learned_weights={"minimal": weight},
            applied_feedback_ids=[feedback_id],
        )

    def test_first_commit_creates_version_one(self):
        with support.app_client() as (_client, app):
            store = SqlProfileStore(app.state.db)
            got = _run(store.commit(USER, self._state(1, 1.0, "fb_1"), 0))
            self.assertEqual(got.version, 1)
            with app.state.db.session() as session:
                row = session.get(ProfileRow, USER)
                self.assertEqual(row.version, 1)

    def test_stale_commit_is_rejected_without_overwriting(self):
        with support.app_client() as (_client, app):
            db = app.state.db
            worker_a = SqlProfileStore(db)
            worker_b = SqlProfileStore(db)

            _run(worker_a.commit(USER, self._state(1, 1.0, "fb_1"), 0))
            with self.assertRaises(StoreConflict):
                _run(worker_b.commit(USER, self._state(1, 9.9, "fb_2"), 0))

            with db.session() as session:
                row = session.get(ProfileRow, USER)
                self.assertEqual(row.version, 1)
                self.assertEqual(row.learned_weights["minimal"], 1.0)
                self.assertEqual(list(row.applied_feedback_ids), ["fb_1"])

    def test_two_workers_reading_same_version_only_one_wins(self):
        with support.app_client() as (_client, app):
            db = app.state.db
            first, second = SqlProfileStore(db), SqlProfileStore(db)
            _run(first.commit(USER, self._state(1, 1.0, "fb_1"), 0))

            results: list[str] = []

            def attempt(store, weight, feedback_id):
                try:
                    _run(store.commit(USER, self._state(2, weight, feedback_id), 1))
                    results.append("ok")
                except StoreConflict:
                    results.append("conflict")

            attempt(first, 2.0, "fb_a")
            attempt(second, 3.0, "fb_b")
            self.assertEqual(sorted(results), ["conflict", "ok"])

            with db.session() as session:
                row = session.get(ProfileRow, USER)
            self.assertEqual(row.version, 2)
            # 只有赢家的那份状态落地，输家没有覆盖
            self.assertEqual(len(row.applied_feedback_ids), 1)
            winner = row.applied_feedback_ids[0]
            self.assertIn(winner, ("fb_a", "fb_b"))
            self.assertEqual(
                row.learned_weights["minimal"], 2.0 if winner == "fb_a" else 3.0
            )


# --------------------------------------------------------------------------- #
# ③ 趋势采集写库
# --------------------------------------------------------------------------- #
class TrendsPersistenceTests(unittest.TestCase):
    def _adapter(self, app) -> SqlInspirationsAdapter:
        return SqlInspirationsAdapter(app.state.db)

    def test_collected_inspiration_is_persisted(self):
        with support.app_client() as (_client, app):
            adapter = self._adapter(app)
            created = _run(
                adapter.add_collected(
                    USER,
                    image_url="https://example.com/trend-a.jpg",
                    tags=["minimal", "commute"],
                    source_url="https://example.com/post-a",
                )
            )
            self.assertIsNotNone(created)

            rows = repo.list_inspirations(app.state.db, USER)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].source_url, "https://example.com/post-a")
            self.assertEqual(rows[0].tags, ["minimal", "commute"])

    def test_same_image_url_is_deduplicated(self):
        with support.app_client() as (_client, app):
            adapter = self._adapter(app)
            payload = dict(
                image_url="https://example.com/trend-b.jpg",
                tags=["bold"],
                source_url="https://example.com/post-b",
            )
            first = _run(adapter.add_collected(USER, **payload))
            second = _run(adapter.add_collected(USER, **payload))
            self.assertIsNotNone(first)
            self.assertIsNone(second, "同一张图被重复写入")
            self.assertEqual(len(repo.list_inspirations(app.state.db, USER)), 1)

    def test_recent_urls_and_api_share_the_same_rows(self):
        with support.app_client() as (client, app):
            adapter = self._adapter(app)
            for index in range(2):
                _run(
                    adapter.add_collected(
                        USER,
                        image_url=f"https://example.com/recent-{index}.jpg",
                        tags=["minimal"],
                        source_url=f"https://example.com/src-{index}",
                    )
                )

            urls = _run(adapter.recent_image_urls(USER, 3))
            self.assertEqual(len(urls), 2)

            items = client.get(
                "/api/v1/inspirations", headers=support.headers()
            ).json()["data"]["items"]
            self.assertEqual(
                sorted(item["image_url"] for item in items), sorted(urls)
            )

            with app.state.db.session() as session:
                rows = session.scalars(select(InspirationRow)).all()
            self.assertEqual(len(rows), 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
