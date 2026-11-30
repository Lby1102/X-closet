"""任务框架（02 / 03）：幂等、状态机、失败与超时、原子认领、超时清理。

对应验收（04）：
    * 「重复点击或重放任务」——同一键获得同一任务，输入不同 409；
    * 「工具失败与空数据」——错误码可见；
    * 03：「running 超时转 failed」「Worker 以原子状态更新认领任务」。
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from app.core.time import now_utc_naive
from app.db.models import JobRow

ANALYZE = "/api/v1/garments:analyze"


class IdempotencyTests(unittest.TestCase):
    def test_same_key_same_input_reuses_job(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            first = support.submit(client, ANALYZE, {"image_id": image_id}, key="k-1")
            second = support.submit(client, ANALYZE, {"image_id": image_id}, key="k-1")
            self.assertEqual(first.status_code, 202)
            self.assertEqual(second.status_code, 202)
            self.assertEqual(
                first.json()["data"]["job_id"], second.json()["data"]["job_id"]
            )

    def test_same_key_different_input_conflicts(self):
        with support.app_client() as (client, _app):
            one = support.upload_id(client)
            two = support.upload_id(client)
            support.submit(client, ANALYZE, {"image_id": one}, key="k-2")
            conflict = support.submit(client, ANALYZE, {"image_id": two}, key="k-2")
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")

    def test_missing_key_is_422(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            response = client.post(
                ANALYZE, headers=support.headers(), json={"image_id": image_id}
            )
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "INVALID_INPUT")

    def test_different_keys_create_different_jobs(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            one = support.submit(client, ANALYZE, {"image_id": image_id}, key="k-3")
            two = support.submit(client, ANALYZE, {"image_id": image_id}, key="k-4")
            self.assertNotEqual(
                one.json()["data"]["job_id"], two.json()["data"]["job_id"]
            )


class QueryTests(unittest.TestCase):
    def test_unknown_job_is_404(self):
        with support.app_client() as (client, _app):
            response = client.get("/api/v1/jobs/job_missing", headers=support.headers())
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "JOB_NOT_FOUND")

    def test_other_users_job_is_404(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            job_id = support.submit(
                client, ANALYZE, {"image_id": image_id}, key="k-5"
            ).json()["data"]["job_id"]
            response = client.get(
                f"/api/v1/jobs/{job_id}", headers=support.headers(support.OTHER)
            )
            self.assertEqual(response.status_code, 404)

    def test_analyze_returns_202_then_succeeds(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client)
            response = support.submit(client, ANALYZE, {"image_id": image_id}, key="k-6")
            self.assertEqual(response.status_code, 202)
            job_id = response.json()["data"]["job_id"]
            job = support.wait_job(client, job_id)
            self.assertEqual(job["status"], "succeeded", job)
            self.assertEqual(job["type"], "garment_analysis")
            self.assertEqual(job["stage"], "finished")
            self.assertIsNone(job["error"])
            self.assertEqual(job["result"]["image_id"], image_id)
            self.assertIn("category", job["result"]["tags"])


class FailureTests(unittest.TestCase):
    def test_business_failure_lands_in_job_error(self):
        """衣橱为空 → Job 失败且 error.code=WARDROBE_EMPTY，但查询仍 200。"""
        with support.app_client() as (client, _app):
            response = support.submit(
                client,
                "/api/v1/plans",
                {
                    "city": "上海",
                    "days": [{"date": "2026-11-25", "scene": "commute"}],
                    "max_items": 3,
                },
                key="p-empty",
            )
            self.assertEqual(response.status_code, 202)
            job = support.wait_job(client, response.json()["data"]["job_id"])
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "WARDROBE_EMPTY")
            self.assertIsNone(job["result"])

    def test_timeout_becomes_task_timeout(self):
        with support.app_client(job_timeout_seconds=0.05) as (client, app):
            services = app.state.services

            async def slow(_ctx):  # noqa: ANN001
                await asyncio.sleep(0.3)
                return {}

            services.jobs.register("recommendation", slow)
            response = support.submit(
                client,
                "/api/v1/recommendations",
                {"city": "上海", "date": "2026-11-25", "scene": "commute"},
                key="slow-1",
            )
            job = support.wait_job(client, response.json()["data"]["job_id"])
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "TASK_TIMEOUT")
            self.assertTrue(job["error"]["retryable"])

    def test_unexpected_exception_becomes_task_failed(self):
        with support.app_client() as (client, app):
            async def boom(_ctx):  # noqa: ANN001
                raise RuntimeError("模型返回了半个 JSON")

            app.state.services.jobs.register("memory_update", boom)
            response = support.submit(
                client,
                "/api/v1/feedback",
                {"outfit_id": "outfit_missing", "action": "like"},
                key="boom-1",
            )
            # 搭配不存在会在提交阶段 404，这里换成直接走任务框架的路径
            self.assertIn(response.status_code, (404, 422))

            jobs = app.state.services.jobs
            job = asyncio.run(
                jobs.submit(
                    user_id=support.USER,
                    path="/test/boom",
                    job_type="memory_update",
                    params={},
                    idempotency_key="boom-2",
                )
            )
            done = asyncio.run(jobs.execute(job.job_id))
            self.assertEqual(done.status.value, "failed")
            self.assertEqual(done.error.code, "TASK_FAILED")


class WorkerSemanticsTests(unittest.TestCase):
    def test_polling_backend_leaves_job_queued(self):
        with support.app_client(job_backend="polling") as (client, app):
            image_id = support.upload_id(client)
            job_id = support.submit(
                client, ANALYZE, {"image_id": image_id}, key="poll-1"
            ).json()["data"]["job_id"]
            self.assertEqual(support.get_job(client, job_id)["status"], "queued")

            # Worker 认领并执行
            asyncio.run(app.state.services.jobs.execute(job_id))
            self.assertEqual(support.get_job(client, job_id)["status"], "succeeded")

    def test_claim_is_atomic_and_runs_once(self):
        with support.app_client(job_backend="polling") as (_client, app):
            jobs = app.state.services.jobs
            calls: list[str] = []

            async def handler(ctx):  # noqa: ANN001
                calls.append(ctx.job_id)
                return {"ok": True}

            jobs.register("inspiration_collection", handler)
            job = asyncio.run(
                jobs.submit(
                    user_id=support.USER,
                    path="/test/claim",
                    job_type="inspiration_collection",
                    params={"style": "minimal"},
                    idempotency_key="claim-1",
                )
            )
            asyncio.run(jobs.execute(job.job_id))
            asyncio.run(jobs.execute(job.job_id))  # 第二个 Worker 拿不到
            self.assertEqual(len(calls), 1)

    def test_stage_and_warnings_are_persisted(self):
        with support.app_client(job_backend="polling") as (_client, app):
            jobs = app.state.services.jobs

            async def handler(ctx):  # noqa: ANN001
                ctx.set_stage("halfway")
                ctx.add_warning("趋势查询失败，已跳过")
                return {"added_count": 0}

            jobs.register("inspiration_collection", handler)
            job = asyncio.run(
                jobs.submit(
                    user_id=support.USER,
                    path="/test/warn",
                    job_type="inspiration_collection",
                    params={},
                    idempotency_key="warn-1",
                )
            )
            done = asyncio.run(jobs.execute(job.job_id))
            self.assertEqual(done.status.value, "succeeded")
            self.assertEqual(done.warnings, ["趋势查询失败，已跳过"])

    def test_sweep_marks_stale_running_as_timeout(self):
        with support.app_client(job_backend="polling") as (client, app):
            image_id = support.upload_id(client)
            job_id = support.submit(
                client, ANALYZE, {"image_id": image_id}, key="stale-1"
            ).json()["data"]["job_id"]

            # 伪造"已经跑了很久"的 running 状态（模拟 Worker 崩了）
            with app.state.db.session() as session:
                row = session.get(JobRow, job_id)
                row.status = "running"
                row.stage = "calling_vision_api"
                row.started_at = now_utc_naive() - timedelta(seconds=9999)

            swept = app.state.services.jobs.sweep_stale()
            self.assertGreaterEqual(swept, 1)
            job = support.get_job(client, job_id)
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "TASK_TIMEOUT")
            self.assertTrue(job["error"]["retryable"])


class DispatchFailureTests(unittest.TestCase):
    """03：投递失败由框架补发 queued 任务 —— 不能把已提交的任务弄丢。"""

    def test_dispatch_failure_keeps_job_queued(self):
        attempts: list[str] = []
        with support.app_client(job_backend="polling") as (_client, app):
            services = app.state.services

            def boom(job_id: str) -> None:
                attempts.append(job_id)
                raise RuntimeError("broker down")

            services.jobs._dispatch_hook = boom

            async def handler(_ctx):  # noqa: ANN001
                return {"added_count": 0}

            services.jobs.register("inspiration_collection", handler)
            job = asyncio.run(
                services.jobs.submit(
                    user_id=support.USER,
                    path="/dispatch/fail",
                    job_type="inspiration_collection",
                    params={"style": "minimal"},
                    idempotency_key="dispatch-1",
                )
            )
            # 投递炸了，但任务还在库里、状态是 queued，调用方拿到的是正常的 Job
            self.assertEqual(job.status.value, "queued")
            self.assertEqual(attempts, [job.job_id])

    def test_redispatch_resends_stuck_queued_job(self):
        with support.app_client(job_backend="polling") as (_client, app):
            services = app.state.services

            def boom(job_id: str) -> None:
                raise RuntimeError("broker down")

            services.jobs._dispatch_hook = boom

            async def handler(_ctx):  # noqa: ANN001
                return {"added_count": 0}

            services.jobs.register("inspiration_collection", handler)
            job = asyncio.run(
                services.jobs.submit(
                    user_id=support.USER,
                    path="/dispatch/retry",
                    job_type="inspiration_collection",
                    params={"style": "minimal"},
                    idempotency_key="dispatch-2",
                )
            )
            self.assertEqual(services.jobs.redispatch_queued(older_than_seconds=0), 0)

            sent: list[str] = []
            services.jobs._dispatch_hook = sent.append
            count = services.jobs.redispatch_queued(older_than_seconds=0)
            self.assertEqual(count, 1)
            self.assertEqual(sent, [job.job_id])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
