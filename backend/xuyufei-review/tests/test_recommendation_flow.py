"""Local integration: Tang's real generate/save loop, synthetic data and drafts."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LEGACY_RECOMMENDATION = ROOT.parent / "tangruibin-recommendation"

import review
from review.wardrobe import using_confirmed_wardrobe_loader

# PR #4 独立分支保留旧目录；合入统一后端后推荐源码迁至 app.tangruibin。
if (LEGACY_RECOMMENDATION / "app" / "schemas.py").exists():
    sys.path.insert(0, str(LEGACY_RECOMMENDATION))
    from app.schemas import Garment, Profile, RecommendationDraft, RecommendationRequest, Weather
    from app.services import RecommendationService, WorkflowError
else:
    sys.path.insert(0, str(ROOT.parent))
    from app.tangruibin.schemas import (
        Garment,
        Profile,
        RecommendationDraft,
        RecommendationRequest,
        Weather,
    )
    from app.tangruibin.services import RecommendationService, WorkflowError

FX = json.loads((ROOT / "docs/contracts/review-check/review-check.v1.json").read_text(encoding="utf-8"))
A = FX["cases"]["A_pass"]["input"]
B = FX["cases"]["B_reject"]["input"]


class RecommendationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def run_scenario(self, cases, *, should_save):
        feedback = []
        owner = A["user_id"]

        async def list_confirmed(user_id):
            self.assertEqual(user_id, owner)
            return [Garment(**g) for g in FX["confirmed_wardrobe_by_user"].get(user_id, [])]

        async def weather_get(city, date):
            return Weather(**A["weather"])

        async def profile_get(user_id):
            return Profile(**A["profile"])

        async def propose(context, issues):
            self.assertEqual(service.recommendations, {})  # No save before acceptance
            draft = cases[len(feedback)]["draft"]
            feedback.append(issues)
            return RecommendationDraft(**draft)

        service = RecommendationService(
            wardrobe=SimpleNamespace(list_confirmed=list_confirmed),
            weather=SimpleNamespace(get=weather_get), profile=SimpleNamespace(get=profile_get),
            stylist=SimpleNamespace(propose=propose), review=review,
        )
        request = RecommendationRequest(city="上海", date="2026-05-18", scene="commute")
        with using_confirmed_wardrobe_loader(list_confirmed):
            if should_save:
                result = await service.generate(owner, request)
                self.assertEqual(result.outfits[0].garment_ids, A["draft"]["outfits"][0]["garment_ids"])
                self.assertEqual(service.recommendations, {(owner, result.recommendation_id): result})
            else:
                with self.assertRaises(WorkflowError) as caught:
                    await service.generate(owner, request)
                self.assertEqual(caught.exception.code, "NO_VALID_OUTFIT")
                self.assertEqual(service.recommendations, {})
        self.assertEqual(len(feedback), len(cases))
        self.assertIsNone(feedback[0])
        if len(cases) == 2:
            self.assertEqual([i["garment_id"] for i in feedback[1]], ["g_fx_missing"])
            self.assertTrue(feedback[1][0]["reason"])

    async def test_a_saved_after_first_review(self):
        await self.run_scenario([A], should_save=True)

    async def test_b_missing_then_repaired_saved_once(self):
        await self.run_scenario([B, A], should_save=True)

    async def test_b_missing_twice_not_saved(self):
        await self.run_scenario([B, B], should_save=False)
