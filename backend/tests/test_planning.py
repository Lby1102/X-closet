"""多日规划（02 · ``POST /plans``，03「多日规划」流程）。

覆盖 04 的验收行「三日行程限制行李」：各日搭配可用，去重后单品数不超过上限。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
