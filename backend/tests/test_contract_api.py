"""02 契约的完整性与错误语义（骨架交付物）。

这里断言的是「接口文档本身」：17 个操作齐全、路径前缀正确、每个都有 summary、
鉴权与错误包装统一 —— 徐宇飞按 /docs 就能接页面。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

#: 02 表格里的 17 个操作（方法, 路径）
EXPECTED_OPERATIONS: set[tuple[str, str]] = {
    ("post", "/api/v1/images"),
    ("post", "/api/v1/garments:analyze"),
    ("post", "/api/v1/garments"),
    ("get", "/api/v1/garments"),
    ("patch", "/api/v1/garments/{garment_id}"),
    ("get", "/api/v1/preferences"),
    ("put", "/api/v1/preferences"),
    ("post", "/api/v1/inspirations"),
    ("get", "/api/v1/inspirations"),
    ("post", "/api/v1/inspirations:collect"),
    ("post", "/api/v1/recommendations"),
    ("get", "/api/v1/recommendations/{recommendation_id}"),
    ("post", "/api/v1/tryons"),
    ("post", "/api/v1/feedback"),
    ("post", "/api/v1/plans"),
    ("post", "/api/v1/assistant/route"),
    ("get", "/api/v1/jobs/{job_id}"),
}


def operations(spec: dict) -> set[tuple[str, str]]:
    """只统计 02 的业务操作（``/api/v1/*``），排除 /healthz 这类运维端点。"""
    return {
        (method, path)
        for path, item in spec["paths"].items()
        if path.startswith("/api/v1/")
        for method in item
        if method in {"get", "post", "put", "patch", "delete"}
    }


class OpenAPITests(unittest.TestCase):
    def test_all_17_operations_present(self):
        with support.app_client() as (client, _app):
            spec = client.get("/openapi.json").json()
        self.assertEqual(operations(spec), EXPECTED_OPERATIONS)
        self.assertEqual(len(operations(spec)), 17)

    def test_every_operation_has_summary(self):
        with support.app_client() as (client, _app):
            spec = client.get("/openapi.json").json()
        for path, item in spec["paths"].items():
            for method, operation in item.items():
                if method not in {"get", "post", "put", "patch", "delete"}:
                    continue
                self.assertTrue(operation.get("summary"), f"{method.upper()} {path}")

    def test_all_business_paths_are_under_api_v1(self):
        with support.app_client() as (client, _app):
            spec = client.get("/openapi.json").json()
        business = [path for path in spec["paths"] if path.startswith("/api/")]
        self.assertEqual(len(business), 14)  # 17 个操作落在 14 条路径上
        for path in business:
            self.assertTrue(path.startswith("/api/v1/"), path)

    def test_docs_page_available(self):
        with support.app_client() as (client, _app):
            self.assertEqual(client.get("/docs").status_code, 200)
            self.assertEqual(client.get("/").status_code, 200)


class AuthAndErrorTests(unittest.TestCase):
    def test_missing_user_is_401_everywhere(self):
        with support.app_client() as (client, _app):
            checks = [
                ("get", "/api/v1/jobs/job_x", None),
                ("get", "/api/v1/garments", None),
                ("post", "/api/v1/plans", {}),
                ("get", "/api/v1/preferences", None),
            ]
            for method, path, body in checks:
                response = client.request(method, path, json=body)
                self.assertEqual(response.status_code, 401, f"{method} {path}")
                self.assertEqual(response.json()["error"]["code"], "UNAUTHORIZED")
                self.assertTrue(response.json()["request_id"])

    def test_unknown_path_uses_error_envelope(self):
        with support.app_client() as (client, _app):
            response = client.get("/api/v1/nope", headers=support.headers())
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertEqual(set(body), {"error", "request_id"})
        self.assertEqual(body["error"]["code"], "NOT_FOUND")

    def test_validation_error_uses_error_envelope(self):
        with support.app_client() as (client, _app):
            response = client.post(
                "/api/v1/plans", headers=support.headers(), json={"city": "上海"}
            )
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["error"]["code"], "INVALID_INPUT")
        self.assertIn("请求字段无效", body["error"]["message"])

    def test_response_carries_request_id_header(self):
        with support.app_client() as (client, _app):
            response = client.get("/api/v1/garments", headers=support.headers())
        self.assertTrue(response.headers.get("X-Request-Id", "").startswith("req_"))
        self.assertEqual(response.json()["request_id"], response.headers["X-Request-Id"])


class MockEndpointTests(unittest.TestCase):
    def test_preferences_roundtrip(self):
        with support.app_client() as (client, _app):
            put = client.put(
                "/api/v1/preferences",
                headers=support.headers(),
                json={"liked_styles": ["minimal"], "avoid_tags": ["neon"]},
            )
            self.assertEqual(put.status_code, 200, put.text)
            got = client.get("/api/v1/preferences", headers=support.headers())
            self.assertEqual(got.json()["data"]["liked_styles"], ["minimal"])
            self.assertEqual(got.json()["data"]["avoid_tags"], ["neon"])

    def test_analyze_unknown_image_is_404(self):
        with support.app_client() as (client, _app):
            response = support.submit(
                client, "/api/v1/garments:analyze", {"image_id": "img_nope"}, key="a-1"
            )
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "IMAGE_NOT_FOUND")

    def test_garment_patch_replaces_tags(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            garment_id = support.add_garment(
                client, image_id, category="top", color="white", pattern="stripe"
            )
            patched = client.patch(
                f"/api/v1/garments/{garment_id}",
                headers=support.headers(),
                json={"tags": {"category": "top", "color": "black"}},
            )
            self.assertEqual(patched.status_code, 200, patched.text)
            tags = patched.json()["data"]["tags"]
            self.assertEqual(tags["color"], "black")
            self.assertIsNone(tags["pattern"])  # 02：提交完整标签，整体替换

    def test_assistant_route_clarifies_when_context_missing(self):
        with support.app_client() as (client, _app):
            response = client.post(
                "/api/v1/assistant/route",
                headers=support.headers(),
                json={"text": "帮我推荐一下"},
            )
            body = response.json()["data"]
            self.assertEqual(response.status_code, 200)
            self.assertEqual(body["action"], "clarify")
            self.assertIn("city", body["missing_fields"])
            self.assertTrue(body["question"])

    def test_assistant_route_dispatches_with_context(self):
        with support.app_client() as (client, _app):
            response = client.post(
                "/api/v1/assistant/route",
                headers=support.headers(),
                json={
                    "text": "帮我推荐一下",
                    "context": {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                },
            )
            body = response.json()["data"]
            self.assertEqual(body["action"], "recommend")
            self.assertEqual(body["missing_fields"], [])
            self.assertIsNone(body["question"])

    def test_tryon_rejects_garment_outside_outfit(self):
        with support.app_client() as (client, _app):
            support.seed_wardrobe(client)
            job = support.wait_job(
                client,
                support.submit(
                    client,
                    "/api/v1/recommendations",
                    {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                    key="r-1",
                ).json()["data"]["job_id"],
            )
            self.assertEqual(job["status"], "succeeded", job)
            recommendation = client.get(
                f"/api/v1/recommendations/{job['result']['recommendation_id']}",
                headers=support.headers(),
            ).json()["data"]
            outfit_id = recommendation["outfits"][0]["outfit_id"]
            person = support.upload_id(client)

            bad = support.submit(
                client,
                "/api/v1/tryons",
                {"person_image_id": person, "outfit_id": outfit_id, "garment_id": "gar_nope"},
                key="t-1",
            )
            self.assertEqual(bad.status_code, 422)

    def test_recommendation_not_found(self):
        with support.app_client() as (client, _app):
            response = client.get(
                "/api/v1/recommendations/rec_nope", headers=support.headers()
            )
            self.assertEqual(response.status_code, 404)


class FeedbackTests(unittest.TestCase):
    def _make_outfit(self, client) -> str:
        support.seed_wardrobe(client)
        job = support.wait_job(
            client,
            support.submit(
                client,
                "/api/v1/recommendations",
                {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                key="fb-rec",
            ).json()["data"]["job_id"],
        )
        outfit_id = job["result"]["outfits"][0]["outfit_id"]
        return outfit_id

    def test_feedback_creates_memory_job(self):
        with support.app_client() as (client, _app):
            outfit_id = self._make_outfit(client)
            response = support.submit(
                client, "/api/v1/feedback", {"outfit_id": outfit_id, "action": "like"},
                key="fb-1",
            )
            self.assertEqual(response.status_code, 201, response.text)
            body = response.json()["data"]
            self.assertTrue(body["feedback_id"])
            job = support.wait_job(client, body["memory_job_id"])
            self.assertEqual(job["status"], "succeeded", job)
            self.assertGreaterEqual(job["result"]["profile_version"], 1)

    def test_feedback_is_idempotent(self):
        with support.app_client() as (client, _app):
            outfit_id = self._make_outfit(client)
            first = support.submit(
                client, "/api/v1/feedback", {"outfit_id": outfit_id, "action": "dislike"},
                key="fb-2",
            ).json()["data"]
            second = support.submit(
                client, "/api/v1/feedback", {"outfit_id": outfit_id, "action": "dislike"},
                key="fb-2",
            ).json()["data"]
            self.assertEqual(first["feedback_id"], second["feedback_id"])
            self.assertEqual(first["memory_job_id"], second["memory_job_id"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
