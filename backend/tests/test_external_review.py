"""徐宇飞复核器（PR #4）的接入适配器。

PR #4 的 ``review`` 包在 ``backend/xuyufei-review/``（目录名带连字符），不能直接 import；
本文件测三件事：

    1. 能按包路径把它加载起来（缺失时安全返回 None）；
    2. 它的 ``check(user_id, draft, weather, profile)`` 被正确调用，结果转成共享模型；
    3. 它要求的 ``confirmed wardrobe loader`` 由我们注入，且**只给当前用户**。

真实 PR #4 存在时额外跑一组；不在（未合并）时那组跳过，用假模块覆盖同样的契约。
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.integration import xuyufei_review
from app.integration.xuyufei_review import (
    ExternalReview,
    is_available,
    load_module,
)
from app.shared.models import RecommendationDraft, Weather


class StubWardrobe:
    """假衣橱：u_1 有两件，u_2 是空的（验证按用户隔离）。"""

    ITEMS = {
        "u_1": [
            {
                "garment_id": "g_top",
                "image_id": "img_1",
                "image_url": "/media/top.jpg",
                "tags": {"category": "top", "color": "white", "warmth": "light"},
            },
            {
                "garment_id": "g_bottom",
                "image_id": "img_2",
                "image_url": "/media/bottom.jpg",
                "tags": {"category": "bottom", "color": "black", "warmth": "light"},
            },
        ]
    }

    async def list(self, user_id: str):
        return [
            SimpleNamespace(**item) if isinstance(item, dict) else item
            for item in self.ITEMS.get(user_id, [])
        ]


class _ItemsWrapper:
    """把 dict 包成带 model_dump 的对象，模拟刘博远的 Garment 模型。"""

    def __init__(self, data: dict) -> None:
        self._data = data

    def model_dump(self, mode: str = "python") -> dict:  # noqa: ARG002
        return dict(self._data)


class StubWardrobeWithModels(StubWardrobe):
    async def list(self, user_id: str):
        return [_ItemsWrapper(item) for item in self.ITEMS.get(user_id, [])]


class FakeReviewModule:
    """按 PR #4 的公开契约写的假复核器。"""

    def __init__(self) -> None:
        self.loader = None
        self.calls: list[dict] = []

    @contextmanager
    def using_confirmed_wardrobe_loader(self, loader):
        previous = self.loader
        self.loader = loader
        try:
            yield
        finally:
            self.loader = previous

    async def check(self, user_id, draft, weather, profile):
        assert self.loader is not None, "没有注入衣橱加载器"
        confirmed = await self.loader(user_id)
        allowed = {item["garment_id"] for item in confirmed}
        garment_ids = [
            garment_id
            for outfit in draft["outfits"]
            for garment_id in outfit["garment_ids"]
        ]
        issues = [
            {"garment_id": garment_id, "reason": "不在已确认衣橱"}
            for garment_id in garment_ids
            if garment_id not in allowed
        ]
        self.calls.append(
            {
                "user_id": user_id,
                "garment_ids": garment_ids,
                "weather": weather.get("apparent_temp_c"),
                "avoid_tags": profile["explicit"]["avoid_tags"],
            }
        )
        return SimpleNamespace(
            model_dump=lambda: {"passed": not issues, "issues": issues}
        )


def weather() -> Weather:
    return Weather(
        apparent_temp_c=20.0,
        rain_probability=10,
        wind_kph=4.0,
        fetched_at="2026-12-06T10:00:00+08:00",
    )


class LoaderTests(unittest.TestCase):
    def test_missing_directory_returns_none(self):
        self.assertFalse(is_available(Path("does-not-exist")))
        self.assertIsNone(load_module(Path("does-not-exist")))

    def test_default_root_points_at_backend_checkout(self):
        root = xuyufei_review.default_root()
        self.assertEqual(root.name, "xuyufei-review")
        self.assertEqual(root.parent.name, "backend")


class AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = FakeReviewModule()
        self.review = ExternalReview(
            StubWardrobeWithModels(), module=self.module
        )

    def _draft(self, *ids: str) -> RecommendationDraft:
        return RecommendationDraft(
            outfits=[{"garment_ids": list(ids), "reason": "测试"}]
        )

    def test_pass_when_all_garments_are_confirmed(self):
        result = asyncio.run(
            self.review.check("u_1", self._draft("g_top", "g_bottom"), weather())
        )
        self.assertTrue(result.passed)
        self.assertEqual(result.issues, [])
        self.assertEqual(self.module.calls[-1]["user_id"], "u_1")

    def test_reject_when_garment_not_in_wardrobe(self):
        result = asyncio.run(
            self.review.check("u_1", self._draft("g_top", "g_missing"), weather())
        )
        self.assertFalse(result.passed)
        self.assertEqual([issue.garment_id for issue in result.issues], ["g_missing"])

    def test_other_user_sees_empty_wardrobe_and_fails(self):
        result = asyncio.run(self.review.check("u_2", self._draft("g_top"), weather()))
        self.assertFalse(result.passed)
        self.assertEqual(result.issues[0].garment_id, "g_top")

    def test_calls_are_recorded_for_review_evidence(self):
        asyncio.run(self.review.check("u_1", self._draft("g_top"), weather()))
        asyncio.run(self.review.check("u_2", self._draft("g_top"), weather()))
        self.assertEqual(len(self.review.calls), 2)
        self.assertEqual(
            [call["user_id"] for call in self.review.calls], ["u_1", "u_2"]
        )
        self.assertEqual(self.review.calls[0]["garment_ids"], ["g_top"])
        self.assertTrue(self.review.calls[0]["passed"])
        self.assertFalse(self.review.calls[1]["passed"])

    def test_empty_draft_short_circuits_without_calling_module(self):
        result = asyncio.run(
            self.review.check("u_1", RecommendationDraft(outfits=[]), weather())
        )
        self.assertTrue(result.passed)
        self.assertEqual(self.module.calls, [])
        self.assertEqual(self.review.calls[-1]["garment_ids"], [])

    def test_weather_and_profile_default_to_neutral(self):
        asyncio.run(self.review.check("u_1", self._draft("g_top"), None, None))
        call = self.module.calls[-1]
        self.assertEqual(call["weather"], 20.0)
        self.assertEqual(call["avoid_tags"], [])

    def test_avoid_tags_from_profile_reach_the_checker(self):
        from app.shared.models import Preferences, Profile

        profile = Profile(explicit=Preferences(avoid_tags=["neon"]))
        asyncio.run(self.review.check("u_1", self._draft("g_top"), weather(), profile))
        self.assertEqual(self.module.calls[-1]["avoid_tags"], ["neon"])

    def test_loader_can_be_configured_without_contextmanager(self):
        """PR #4 的 __init__ 只导出 configure/clear 时也要能工作。"""

        class OnlyConfigureModule:
            def __init__(self) -> None:
                self.loader = None
                self.configured = 0
                self.cleared = 0

            def configure_confirmed_wardrobe_loader(self, loader):
                self.loader = loader
                self.configured += 1

            def clear_confirmed_wardrobe_loader(self):
                self.loader = None
                self.cleared += 1

            async def check(self, user_id, draft, weather, profile):
                confirmed = await self.loader(user_id)
                return SimpleNamespace(
                    model_dump=lambda: {
                        "passed": bool(confirmed),
                        "issues": [] if confirmed else [
                            {"garment_id": "x", "reason": "空衣橱"}
                        ],
                    }
                )

        module = OnlyConfigureModule()
        review = ExternalReview(StubWardrobeWithModels(), module=module)
        result = asyncio.run(review.check("u_1", self._draft("g_top"), weather()))
        self.assertTrue(result.passed)
        self.assertEqual((module.configured, module.cleared), (1, 1))
        self.assertIsNone(module.loader)


@unittest.skipUnless(
    is_available(), "backend/xuyufei-review 不在（PR #4 未合入）"
)
class RealReviewIntegrationTests(unittest.TestCase):
    """真跑一次 PR #4 的实现（合入后自动生效）。"""

    def setUp(self) -> None:
        self.review = ExternalReview(StubWardrobeWithModels())

    def test_real_checker_rejects_missing_garment(self):
        draft = RecommendationDraft(
            outfits=[{"garment_ids": ["g_top", "g_missing"], "reason": "验收"}]
        )
        result = asyncio.run(self.review.check("u_1", draft, weather()))
        self.assertFalse(result.passed)
        self.assertIn("g_missing", [issue.garment_id for issue in result.issues])
        self.assertEqual(self.review.calls[-1]["backend"], "xuyufei-review")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
