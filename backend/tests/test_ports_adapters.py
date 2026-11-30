"""端口适配器：把 03 形状的 ``stylist.propose`` / ``review.check`` 接进多日规划。

这两条是唐睿彬（PR #2）与徐宇飞正在对的接口，形状见 03 的「Agent 与页面的输入与输出」：

    await stylist.propose(user_id, input, context, review?) -> {outfits:[{garment_ids, reason}]}
    await review.check(user_id, draft, weather, profile)    -> {passed, issues:[{garment_id, reason}]}
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from app.guozijun.planning import PlanningService
from app.guozijun.ports import ReviewPortAdapter, StylistPortAdapter
from app.shared.models import (
    OutfitDraft,
    RecommendationDraft,
    ReviewIssue,
    ReviewResult,
    Weather,
)

DAY = date(2026, 12, 10)


def sample_weather() -> Weather:
    return Weather(
        apparent_temp_c=20.0,
        rain_probability=10,
        wind_kph=5.0,
        fetched_at="2026-12-10T09:00:00+08:00",
        city="上海",
        date=DAY,
    )


class _Day:
    def __init__(self, index: int = 0) -> None:
        self.index = index
        self.date = DAY
        self.scene = "commute"


class StylistAdapterTests(unittest.TestCase):
    def test_passes_context_and_returns_first_outfit(self):
        seen: dict = {}

        async def propose(user_id, payload, context, review):
            seen["user_id"] = user_id
            seen["payload"] = payload
            seen["context"] = context
            return RecommendationDraft(
                outfits=[OutfitDraft(garment_ids=["g1", "g2"], reason="极简通勤")]
            )

        adapter = StylistPortAdapter(propose)
        ids, reason = asyncio.run(
            adapter.propose(
                user_id="u_1",
                day=_Day(),
                weather=sample_weather(),
                candidates=["g1", "g2", "g3"],
                avoid_tags=["neon"],
                allowed=None,
            )
        )
        self.assertEqual(ids, ["g1", "g2"])
        self.assertEqual(reason, "极简通勤")
        self.assertEqual(seen["context"]["date"], "2026-12-10")
        self.assertEqual(seen["context"]["scene"], "commute")
        self.assertEqual(seen["context"]["avoid_tags"], ["neon"])
        self.assertIsNone(seen["context"]["allowed_garment_ids"])

    def test_sync_propose_is_supported(self):
        def propose(user_id, payload, context, review):
            return {"outfits": [{"garment_ids": ["g9"], "reason": "同步实现"}]}

        adapter = StylistPortAdapter(propose)
        ids, reason = asyncio.run(
            adapter.propose(
                user_id="u_1",
                day=_Day(),
                weather=sample_weather(),
                candidates=[],
                avoid_tags=[],
            )
        )
        self.assertEqual(ids, ["g9"])
        self.assertEqual(reason, "同步实现")

    def test_allowed_set_violation_counts_as_no_outfit(self):
        async def propose(*_args, **_kwargs):
            return RecommendationDraft(
                outfits=[OutfitDraft(garment_ids=["g1", "g2", "g3"], reason="x")]
            )

        adapter = StylistPortAdapter(propose)
        ids, reason = asyncio.run(
            adapter.propose(
                user_id="u_1",
                day=_Day(),
                weather=sample_weather(),
                candidates=[],
                avoid_tags=[],
                allowed={"g1", "g2"},  # g3 超出行李上限
            )
        )
        self.assertEqual((ids, reason), ([], ""))

    def test_allowed_set_respected(self):
        async def propose(*_args, **_kwargs):
            return RecommendationDraft(
                outfits=[OutfitDraft(garment_ids=["g1", "g2"], reason="ok")]
            )

        adapter = StylistPortAdapter(propose)
        ids, _reason = asyncio.run(
            adapter.propose(
                user_id="u_1",
                day=_Day(),
                weather=sample_weather(),
                candidates=[],
                avoid_tags=[],
                allowed={"g1", "g2", "g4"},
            )
        )
        self.assertEqual(ids, ["g1", "g2"])

    def test_empty_draft_returns_empty(self):
        async def propose(*_args, **_kwargs):
            return RecommendationDraft(outfits=[])

        adapter = StylistPortAdapter(propose)
        self.assertEqual(
            asyncio.run(
                adapter.propose(
                    user_id="u_1",
                    day=_Day(),
                    weather=sample_weather(),
                    candidates=[],
                    avoid_tags=[],
                )
            ),
            ([], ""),
        )


class ReviewAdapterTests(unittest.TestCase):
    def test_dict_result_maps_to_issues(self):
        async def check(user_id, draft, weather, profile):
            self.assertIsInstance(draft, RecommendationDraft)
            self.assertEqual(draft.outfits[0].garment_ids, ["g1", "g_missing"])
            return {
                "passed": False,
                "issues": [
                    {"garment_id": "g_missing", "reason": "不在已确认衣橱"}
                ],
            }

        adapter = ReviewPortAdapter(check)
        passed, issues = asyncio.run(
            adapter.check(
                user_id="u_1",
                garment_ids=["g1", "g_missing"],
                weather=sample_weather(),
                avoid_tags=[],
                known={"g1"},
            )
        )
        self.assertFalse(passed)
        self.assertEqual(issues, ["g_missing: 不在已确认衣橱"])

    def test_model_result_and_sync_check(self):
        def check(user_id, draft, weather, profile):
            return ReviewResult(passed=True)

        adapter = ReviewPortAdapter(check)
        passed, issues = asyncio.run(
            adapter.check(
                user_id="u_1",
                garment_ids=["g1"],
                weather=sample_weather(),
                avoid_tags=[],
                known={"g1"},
            )
        )
        self.assertTrue(passed)
        self.assertEqual(issues, [])

    def test_converts_issues_to_strings(self):
        async def check(*_args, **_kwargs):
            return ReviewResult(
                passed=False, issues=[ReviewIssue(garment_id="g2", reason="气温不符")]
            )

        adapter = ReviewPortAdapter(check)
        _passed, issues = asyncio.run(
            adapter.check(
                user_id="u_1",
                garment_ids=["g2"],
                weather=sample_weather(),
                avoid_tags=[],
                known={"g2"},
            )
        )
        self.assertEqual(issues, ["g2: 气温不符"])

    def test_empty_outfit_is_rejected_without_calling_check(self):
        async def check(*_args, **_kwargs):  # pragma: no cover - 不应被调用
            raise AssertionError("空搭配不该进复核器")

        adapter = ReviewPortAdapter(check)
        passed, issues = asyncio.run(
            adapter.check(
                user_id="u_1",
                garment_ids=[],
                weather=sample_weather(),
                avoid_tags=[],
                known=set(),
            )
        )
        self.assertFalse(passed)
        self.assertEqual(issues, ["搭配为空"])

    def test_avoid_tags_flow_into_profile(self):
        seen: dict = {}

        async def check(user_id, draft, weather, profile):
            seen["profile"] = profile
            return ReviewResult(passed=True)

        adapter = ReviewPortAdapter(check)
        asyncio.run(
            adapter.check(
                user_id="u_1",
                garment_ids=["g1"],
                weather=sample_weather(),
                avoid_tags=["neon", "leather"],
                known={"g1"},
            )
        )
        self.assertEqual(seen["profile"].explicit.avoid_tags, ["neon", "leather"])


class PlanWithTeamAdaptersTests(unittest.TestCase):
    """端到端：用 03 形状的假实现驱动多日规划，证明接口可插拔。"""

    def test_plan_runs_with_team_shaped_ports(self):
        with support.app_client(weather_fixtures="hot") as (client, app):
            support.seed_wardrobe(client)
            services = app.state.services

            async def propose(user_id, payload, context, review):
                allowed = context.get("allowed_garment_ids")
                picked: dict[str, str] = {}
                for garment in context["garments"]:
                    if allowed is not None and garment.garment_id not in allowed:
                        continue
                    picked.setdefault(garment.tags.category.value, garment.garment_id)
                ids = [picked[key] for key in ("top", "bottom", "shoes") if key in picked]
                if len(ids) < 2:
                    return RecommendationDraft(outfits=[])
                return RecommendationDraft(
                    outfits=[OutfitDraft(garment_ids=ids, reason="团队形状的生成器")]
                )

            async def check(user_id, draft, weather, profile):
                return ReviewResult(passed=True)

            planning = PlanningService(
                services.db,
                services.settings,
                services.weather,
                stylist=StylistPortAdapter(propose),
                reviewer=ReviewPortAdapter(check),
            )
            result = asyncio.run(
                planning.build(
                    user_id=support.USER,
                    city="上海",
                    days=[
                        {"date": date(2026, 12, 10), "scene": "commute"},
                        {"date": date(2026, 12, 11), "scene": "casual"},
                        {"date": date(2026, 12, 12), "scene": "business"},
                    ],
                    max_items=5,
                )
            )
            self.assertEqual(len(result.days), 3)
            self.assertLessEqual(len(result.packing_garment_ids), 5)
            self.assertTrue(
                all(day.outfit.reason == "团队形状的生成器" for day in result.days)
            )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
