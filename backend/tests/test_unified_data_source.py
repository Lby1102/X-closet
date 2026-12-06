"""统一数据源与装配的验收（群里约定的三条边界）。

验收口径（徐宇飞 / 刘博远 / 唐睿彬在群里确认的）：

    1. 同一件「确认入库」的单品，入库查询、推荐、复核读到**同一个 garment_id**；
    2. 其他用户读不到，也复核不通过；
    3. 复核接口留实际调用记录（``services.review.calls``）。

另外钉住装配结果：``garment_analysis`` / ``memory_update`` / ``recommendation``
必须来自真实模块，而不是契约占位。
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from app.db.models import ProfileRow
from app.shared.models import RecommendationDraft

USER = support.USER
OTHER = support.OTHER


def _run(coro):
    """在测试线程里跑到 async 服务（这些端口都是同步 SQL，不需要共享事件循环）。"""
    return asyncio.run(coro)


class AssemblyTests(unittest.TestCase):
    def test_real_modules_replace_mock_handlers(self):
        with support.app_client() as (_client, app):
            services = app.state.services
            self.assertEqual(services.handlers["garment_analysis"], "liuboyuan")
            self.assertEqual(services.handlers["memory_update"], "liuboyuan")
            self.assertEqual(services.handlers["recommendation"], "tangruibin")
            self.assertEqual(services.handlers["plan"], "guozijun")

            self.assertEqual(type(services.wardrobe).__name__, "WardrobeService")
            self.assertEqual(type(services.recommendation).__name__, "RecommendationService")
            # 复核：内置 SQL 版，或徐宇飞的真实现（PR #4 合入后 auto 会切过去）
            self.assertIn(
                type(services.review).__name__,
                {"SqlWardrobeReview", "ExternalReview"},
            )
            self.assertTrue(hasattr(services.review, "calls"))

    def test_healthz_reports_real_handlers(self):
        with support.app_client() as (client, _app):
            body = client.get("/healthz").json()
            self.assertEqual(body["handlers"]["garment_analysis"], "liuboyuan")
            self.assertEqual(body["handlers"]["recommendation"], "tangruibin")
            self.assertEqual(body["assembly"]["wardrobe"], "WardrobeService")
            self.assertIn(
                body["assembly"]["review"], {"SqlWardrobeReview", "ExternalReview"}
            )


class ReviewBackendSelectionTests(unittest.TestCase):
    """``XCLOSET_REVIEW_BACKEND`` 三种取值的装配结果。"""

    def test_sql_forces_builtin_reviewer(self):
        with support.app_client(review_backend="sql") as (_client, app):
            self.assertEqual(
                type(app.state.services.review).__name__, "SqlWardrobeReview"
            )

    def test_external_without_pr4_raises(self):
        from app.core.config import Settings
        from app.guozijun.bootstrap import build_services
        from app.integration.xuyufei_review import is_available

        if is_available():
            self.skipTest("PR #4 已合入，external 可用")

        import tempfile

        tmp = Path(tempfile.mkdtemp(prefix="xcloset_ext_"))
        settings = Settings(
            database_url=f"sqlite:///{(tmp / 'e.db').as_posix()}",
            media_root=str(tmp / "uploads"),
            review_backend="external",
        )
        with self.assertRaises(RuntimeError):
            build_services(settings)

    def test_auto_falls_back_to_sql_without_pr4(self):
        with support.app_client(review_backend="auto") as (_client, app):
            reviewer = app.state.services.review
            self.assertTrue(hasattr(reviewer, "check"))


class SingleGarmentSourceTests(unittest.TestCase):
    def test_new_garment_is_the_same_row_for_intake_wardrobe_and_review(self):
        with support.app_client() as (client, app):
            image_id = support.upload_id(client)
            garment_id = support.add_garment(
                client, image_id, category="top", color="white", style_tags=["minimal"]
            )
            services = app.state.services

            # ① 入库查询（GET /garments，读 garments 表）
            items = client.get("/api/v1/garments", headers=support.headers()).json()["data"]["items"]
            self.assertEqual([item["garment_id"] for item in items], [garment_id])

            # ② 衣橱服务（推荐读的同一个 WardrobeService）
            wardrobe_ids = [item.garment_id for item in _run(services.wardrobe.list(USER))]
            self.assertEqual(wardrobe_ids, [garment_id])

            # ③ 复核：同一 garment_id 通过，并留调用记录
            draft = RecommendationDraft(
                outfits=[{"garment_ids": [garment_id], "reason": "验收"}]
            )
            result = _run(services.review.check(USER, draft, None, None))
            self.assertTrue(result.passed, result)
            self.assertEqual(services.review.calls[-1]["garment_ids"], [garment_id])
            self.assertEqual(services.review.calls[-1]["user_id"], USER)

    def test_other_user_cannot_read_or_review_the_garment(self):
        with support.app_client() as (client, app):
            image_id = support.upload_id(client, user=USER)
            garment_id = support.add_garment(client, image_id, user=USER)
            services = app.state.services

            other_items = client.get(
                "/api/v1/garments", headers=support.headers(user=OTHER)
            ).json()["data"]["items"]
            self.assertEqual(other_items, [])

            self.assertEqual(_run(services.wardrobe.list(OTHER)), [])

            draft = RecommendationDraft(
                outfits=[{"garment_ids": [garment_id], "reason": "越权"}]
            )
            result = _run(services.review.check(OTHER, draft, None, None))
            self.assertFalse(result.passed)
            self.assertEqual(result.issues[0].garment_id, garment_id)


class RecommendationSourceTests(unittest.TestCase):
    def test_recommendation_uses_sql_wardrobe_and_review_records_the_call(self):
        with support.app_client() as (client, app):
            seeded = set(support.seed_wardrobe(client))
            services = app.state.services

            job = support.wait_job(
                client,
                support.submit(
                    client,
                    "/api/v1/recommendations",
                    {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                    key="unified-rec-1",
                ).json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "succeeded", job)

            used: set[str] = set()
            for outfit in job["result"]["outfits"]:
                used.update(outfit["garment_ids"])
            self.assertTrue(used)
            self.assertTrue(used <= seeded, f"推荐用了不在衣橱里的单品：{used - seeded}")

            recorded = services.review.calls[-1]
            self.assertEqual(recorded["user_id"], USER)
            self.assertEqual(set(recorded["garment_ids"]), used)
            self.assertTrue(recorded["passed"])

            # GET /recommendations/{id} 与 Job 结果指向同一组 outfits 行
            saved = client.get(
                f"/api/v1/recommendations/{job['result']['recommendation_id']}",
                headers=support.headers(),
            ).json()["data"]
            self.assertEqual(
                [outfit["outfit_id"] for outfit in saved["outfits"]],
                [outfit["outfit_id"] for outfit in job["result"]["outfits"]],
            )

    def test_recommendation_for_empty_wardrobe_fails_with_wardrobe_empty(self):
        with support.app_client() as (client, _app):
            job = support.wait_job(
                client,
                support.submit(
                    client,
                    "/api/v1/recommendations",
                    {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                    key="unified-rec-empty",
                    user=OTHER,
                ).json()["data"]["job_id"],
                user=OTHER,
            )
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "WARDROBE_EMPTY")


class ProfileSourceTests(unittest.TestCase):
    def test_preferences_endpoint_is_read_by_memory(self):
        with support.app_client() as (client, app):
            client.put(
                "/api/v1/preferences",
                headers=support.headers(),
                json={"liked_styles": ["minimal"], "avoid_tags": ["red"]},
            )
            profile = _run(app.state.services.memory.get(USER))
            self.assertEqual(list(profile.explicit.avoid_tags), ["red"])
            self.assertEqual(list(profile.explicit.liked_styles), ["minimal"])

    def test_feedback_memory_job_writes_profile_row(self):
        with support.app_client() as (client, app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(
                    client,
                    "/api/v1/recommendations",
                    {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                    key="unified-fb-rec",
                ).json()["data"]["job_id"],
            )
            outfit_id = job["result"]["outfits"][0]["outfit_id"]
            feedback = support.submit(
                client,
                "/api/v1/feedback",
                {"outfit_id": outfit_id, "action": "like"},
                key="unified-fb-1",
            ).json()["data"]
            memory_job = support.wait_job(client, feedback["memory_job_id"])
            self.assertEqual(memory_job["status"], "succeeded", memory_job)
            self.assertGreaterEqual(memory_job["result"]["profile_version"], 1)

            with app.state.services.db.session() as session:
                row = session.get(ProfileRow, USER)
                self.assertIsNotNone(row)
                self.assertGreaterEqual(row.version, 1)
                self.assertIn(feedback["feedback_id"], list(row.applied_feedback_ids))


class ReviewInjectionTests(unittest.TestCase):
    """徐宇飞的 review.check（PR #4）只差一个注入点：签名一致，直接替换即可。"""

    def test_custom_review_checker_sees_the_same_garment_ids(self):
        import shutil
        import tempfile

        from fastapi.testclient import TestClient

        from app.core.config import Settings
        from app.guozijun.bootstrap import build_services
        from app.main import create_app
        from app.shared.models import ReviewResult

        seen: list[dict] = []

        class ExternalReview:
            async def check(self, user_id, draft, weather, profile):
                ids = [
                    garment_id
                    for outfit in draft.outfits
                    for garment_id in outfit.garment_ids
                ]
                seen.append({"user_id": user_id, "garment_ids": ids})
                return ReviewResult(passed=True, issues=[])

        tmp = Path(tempfile.mkdtemp(prefix="xcloset_review_"))
        settings = Settings(
            job_backend="inline",
            weather_fixtures="hot",
            database_url=f"sqlite:///{(tmp / 'r.db').as_posix()}",
            media_root=str(tmp / "uploads"),
            preset_users="u_1,u_2",
        )
        services = build_services(settings, review=ExternalReview())
        application = create_app(settings, services=services, start_worker=False)
        try:
            with TestClient(application) as client:
                seeded = set(support.seed_wardrobe(client))
                job = support.wait_job(
                    client,
                    support.submit(
                        client,
                        "/api/v1/recommendations",
                        {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                        key="inject-review-1",
                    ).json()["data"]["job_id"],
                )
                self.assertEqual(job["status"], "succeeded", job)
                self.assertTrue(seen, "推荐流程没有调用注入的复核器")
                used = {
                    garment_id
                    for outfit in job["result"]["outfits"]
                    for garment_id in outfit["garment_ids"]
                }
                self.assertEqual(set(seen[-1]["garment_ids"]), used)
                self.assertTrue(used <= seeded)
                self.assertEqual(seen[-1]["user_id"], USER)
        finally:
            services.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
