"""多日规划（02 · ``POST /plans``，03「多日规划」流程）。

覆盖 04 的验收行「三日行程限制行李」：各日搭配可用，去重后单品数不超过上限。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import OutfitRow, PlanRow
from app.shared.models import RecommendationDraft
from app.tangruibin.adapters import RuleBasedStylist

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

PLANS = "/api/v1/plans"


def plan_body(days: int = 3, max_items: int = 5, city: str = "上海") -> dict:
    scenes = ["commute", "casual", "business"]
    return {
        "city": city,
        "days": [
            {"date": f"2026-11-{25 + index}", "scene": scenes[index % 3]}
            for index in range(days)
        ],
        "max_items": max_items,
    }


class PlanValidationTests(unittest.TestCase):
    def test_more_than_7_days_is_422(self):
        with support.app_client() as (client, _app):
            response = support.submit(client, PLANS, plan_body(days=8), key="v-1")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "INVALID_INPUT")

    def test_zero_days_is_422(self):
        with support.app_client() as (client, _app):
            response = support.submit(client, PLANS, plan_body(days=0), key="v-2")
            self.assertEqual(response.status_code, 422)

    def test_max_items_zero_is_422(self):
        with support.app_client() as (client, _app):
            response = support.submit(
                client, PLANS, plan_body(days=1, max_items=0), key="v-3"
            )
            self.assertEqual(response.status_code, 422)

    def test_bad_scene_is_422(self):
        with support.app_client() as (client, _app):
            body = {
                "city": "上海",
                "days": [{"date": "2026-11-25", "scene": "party"}],
                "max_items": 3,
            }
            response = support.submit(client, PLANS, body, key="v-4")
            self.assertEqual(response.status_code, 422)

    def test_missing_key_is_422(self):
        with support.app_client() as (client, _app):
            response = client.post(PLANS, headers=support.headers(), json=plan_body())
            self.assertEqual(response.status_code, 422)


class PlanFlowTests(unittest.TestCase):
    def test_three_days_within_max_items(self):
        """04：三日行程限制行李 —— 去重后单品数不超过上限。"""
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            response = support.submit(
                client, PLANS, plan_body(days=3, max_items=5), key="p-1"
            )
            self.assertEqual(response.status_code, 202)
            job = support.wait_job(client, response.json()["data"]["job_id"])
            self.assertEqual(job["status"], "succeeded", job)
            result = job["result"]

            self.assertTrue(result["plan_id"].startswith("plan_"))
            self.assertEqual(len(result["days"]), 3)
            packing = result["packing_garment_ids"]
            self.assertLessEqual(len(packing), 5)
            self.assertEqual(len(set(packing)), len(packing))

            for day in result["days"]:
                outfit = day["outfit"]
                self.assertTrue(outfit["outfit_id"])
                self.assertGreaterEqual(len(outfit["garment_ids"]), 2)
                self.assertTrue(outfit["reason"])
                for garment_id in outfit["garment_ids"]:
                    self.assertIn(garment_id, packing)

    def test_result_shape_matches_02(self):
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=1), key="p-2")
                .json()["data"]["job_id"],
            )
            result = job["result"]
            self.assertEqual(set(result), {"plan_id", "days", "packing_garment_ids"})
            self.assertEqual(set(result["days"][0]), {"date", "outfit"})
            self.assertEqual(
                set(result["days"][0]["outfit"]), {"outfit_id", "garment_ids", "reason"}
            )

    def test_garment_ids_all_exist_in_wardrobe(self):
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=3), key="p-3")
                .json()["data"]["job_id"],
            )
            wardrobe = {
                item["garment_id"]
                for item in client.get(
                    "/api/v1/garments", headers=support.headers()
                ).json()["data"]["items"]
            }
            used = {
                garment_id
                for day in job["result"]["days"]
                for garment_id in day["outfit"]["garment_ids"]
            }
            self.assertTrue(used.issubset(wardrobe))

    def test_over_limit_is_adjusted_once_with_warning(self):
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)  # 6 件，3 天轮转必然超过 5
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=3, max_items=5), key="p-4")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "succeeded", job)
            self.assertLessEqual(len(job["result"]["packing_garment_ids"]), 5)
            self.assertTrue(
                any("超过" in warning or "调整" in warning for warning in job["warnings"]),
                job["warnings"],
            )

    def test_impossible_limit_fails_cleanly(self):
        """上限 1 件不可能配出上装+下装，必须 PLAN_CONSTRAINT_UNSATISFIED 而不是返回半套。"""
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=2, max_items=1), key="p-5")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "PLAN_CONSTRAINT_UNSATISFIED")

    def test_empty_wardrobe_fails(self):
        with support.app_client() as (client, _app):
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=1), key="p-6")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "WARDROBE_EMPTY")

    def test_weather_failure_terminates_plan(self):
        with support.app_client(weather_fixtures="off") as (client, _app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=2), key="p-7")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "WEATHER_UNAVAILABLE")

    def test_cold_rain_plan_adds_outerwear(self):
        """04：切换晴热和降温有雨 —— 降温有雨时要加外套。"""
        with support.app_client(weather_fixtures="rain") as (client, _app):
            support.seed_wardrobe(client, warm=True)
            for _ in range(2):
                image_id = support.upload_id(client)
                support.add_garment(
                    client, image_id, category="outerwear", color="olive", warmth="warm"
                )
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=2, max_items=8), key="p-8")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "succeeded", job)
            categories = {
                item["garment_id"]: item["tags"]["category"]
                for item in client.get(
                    "/api/v1/garments", headers=support.headers()
                ).json()["data"]["items"]
            }
            used_categories = {
                categories.get(garment_id)
                for day in job["result"]["days"]
                for garment_id in day["outfit"]["garment_ids"]
            }
            self.assertIn("outerwear", used_categories)
            self.assertIn("外套", job["result"]["days"][0]["outfit"]["reason"])

    def test_plan_is_idempotent(self):
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            body = plan_body(days=2)
            first = support.submit(client, PLANS, body, key="p-9")
            second = support.submit(client, PLANS, body, key="p-9")
            self.assertEqual(
                first.json()["data"]["job_id"], second.json()["data"]["job_id"]
            )


class RecordingVisualGateway:
    def __init__(self, reject_calls):
        self.reject_calls = set(reject_calls)
        self.calls = []

    async def complete(self, prompt, images, json_mode):
        payload = json.loads(prompt.split("\n待复核信息：", 1)[1])
        self.calls.append({"payload": payload, "image_count": len(images)})
        issues = []
        if len(self.calls) in self.reject_calls:
            garment_id = payload["draft"]["outfits"][0]["garment_ids"][0]
            issues = [{"garment_id": garment_id, "reason": "请更换这件上衣"}]
        return json.dumps({"passed": not issues, "issues": issues})


class PlanReviewRevisionTests(unittest.TestCase):
    def visual_app(self):
        return support.app_client(
            visual_review_enabled=True,
            vision_api_key="planning-test-key",
            vision_base_url="https://planning.invalid/v1",
            vision_model="planning-test",
            review_backend="sql",
        )

    def test_visual_review_repairs_once_and_saves_final_packing(self):
        gateway = RecordingVisualGateway(reject_calls={1})
        with patch("app.integration.model_gateway.ModelGateway.from_settings", return_value=gateway):
            with self.visual_app() as (client, app):
                ids = support.seed_wardrobe(client)
                recorded_issues = []
                fallback = RuleBasedStylist()

                class RecordingStylist:
                    async def propose(self, context, previous_issues=None):
                        recorded_issues.append(previous_issues)
                        return await fallback.propose(context, previous_issues)

                app.state.services.recommendation.stylist = RecordingStylist()
                job = support.wait_job(
                    client,
                    support.submit(client, PLANS, plan_body(days=1, max_items=3), key="repair-pass")
                    .json()["data"]["job_id"],
                )
                self.assertEqual(job["status"], "succeeded", job)
                self.assertEqual(len(gateway.calls), 2)
                self.assertEqual([call["image_count"] for call in gateway.calls], [3, 3])
                self.assertEqual(recorded_issues, [None, [{"garment_id": ids[0], "reason": "请更换这件上衣"}]])
                final_ids = job["result"]["days"][0]["outfit"]["garment_ids"]
                self.assertIn(ids[1], final_ids)
                self.assertNotIn(ids[0], final_ids)
                self.assertEqual(job["result"]["packing_garment_ids"], final_ids)
                with app.state.db.session() as session:
                    saved = session.get(PlanRow, job["result"]["plan_id"])
                    self.assertEqual(saved.packing_garment_ids, final_ids)
                    self.assertEqual(saved.days[0]["outfit"]["garment_ids"], final_ids)

    def test_second_visual_rejection_stops_without_third_generation_or_save(self):
        gateway = RecordingVisualGateway(reject_calls={1, 2})
        with patch("app.integration.model_gateway.ModelGateway.from_settings", return_value=gateway):
            with self.visual_app() as (client, app):
                support.seed_wardrobe(client)
                stylist = app.state.services.recommendation.stylist
                propose = AsyncMock(wraps=stylist.propose)
                stylist.propose = propose
                job = support.wait_job(
                    client,
                    support.submit(client, PLANS, plan_body(days=1), key="repair-fail")
                    .json()["data"]["job_id"],
                )
                self.assertEqual(job["status"], "failed", job)
                self.assertEqual(job["error"]["code"], "NO_VALID_OUTFIT")
                self.assertEqual(propose.await_count, 2)
                self.assertEqual(len(gateway.calls), 2)
                with app.state.db.session() as session:
                    self.assertEqual(session.scalar(select(func.count()).select_from(PlanRow)), 0)
                    self.assertEqual(session.scalar(select(func.count()).select_from(OutfitRow)), 0)

    def test_review_replacement_cannot_exceed_cross_day_packing_limit(self):
        gateway = RecordingVisualGateway(reject_calls={2})
        with patch("app.integration.model_gateway.ModelGateway.from_settings", return_value=gateway):
            with self.visual_app() as (client, app):
                ids = support.seed_wardrobe(client)
                generations = []

                class SharedOutfitStylist:
                    async def propose(self, context, previous_issues=None):
                        generations.append(previous_issues)
                        top = ids[1] if previous_issues else ids[0]
                        return RecommendationDraft(outfits=[{
                            "garment_ids": [top, ids[2], ids[4]],
                            "reason": "修订搭配" if previous_issues else "共享搭配",
                        }])

                app.state.services.recommendation.stylist = SharedOutfitStylist()
                job = support.wait_job(
                    client,
                    support.submit(client, PLANS, plan_body(days=2, max_items=3), key="repair-limit")
                    .json()["data"]["job_id"],
                )
                self.assertEqual(job["status"], "failed", job)
                self.assertEqual(job["error"]["code"], "PLAN_CONSTRAINT_UNSATISFIED")
                self.assertEqual(len(generations), 3)
                self.assertEqual(len(gateway.calls), 3)
                with app.state.db.session() as session:
                    self.assertEqual(session.scalar(select(func.count()).select_from(PlanRow)), 0)
                    self.assertEqual(session.scalar(select(func.count()).select_from(OutfitRow)), 0)

    def test_legacy_stylist_signature_can_regenerate_after_rejection(self):
        with support.app_client() as (client, app):
            ids = support.seed_wardrobe(client)

            class LegacyStylist:
                def __init__(self):
                    self.calls = 0

                async def propose(self, *, user_id, day, weather, candidates, avoid_tags, allowed=None):
                    self.calls += 1
                    return [ids[0] if self.calls == 1 else ids[1], ids[2]], "legacy revision"

            class Reviewer:
                async def check(self, *, user_id, garment_ids, weather, avoid_tags, known):
                    return ids[0] not in garment_ids, [f"{ids[0]}: replace top"]

            stylist = LegacyStylist()
            app.state.services.planning.stylist = stylist
            app.state.services.planning.reviewer = Reviewer()
            job = support.wait_job(
                client,
                support.submit(client, PLANS, plan_body(days=1, max_items=2), key="legacy-repair")
                .json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "succeeded", job)
            self.assertEqual(stylist.calls, 2)
            self.assertEqual(job["result"]["packing_garment_ids"], [ids[1], ids[2]])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
