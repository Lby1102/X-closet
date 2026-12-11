"""HTTP 冒烟脚本：对着一个已经跑起来的服务走一遍主链路。

用途：给前端/联调同学一个"我这边起好了没"的自检工具，也方便 CI 里跑。

    # 终端 1
    python -m uvicorn app.main:app --port 8000
    # 终端 2
    python scripts/smoke_http.py --base http://127.0.0.1:8000

退出码 0 = 全通过；1 = 有断言失败（会打印失败项）。
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

import httpx

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200 + b"\xff\xd9"

PASS = 0
FAIL = 0


def check(label: str, ok: bool, detail: Any = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}  {detail}")


def poll(
    client: httpx.Client,
    base: str,
    job_id: str,
    headers: dict[str, str],
    timeout: float = 15.0,
) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        response = client.get(f"{base}/api/v1/jobs/{job_id}", headers=headers)
        if response.status_code != 200:
            return {"status": "error", "error": response.json()}
        job = response.json()["data"]
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.1)
    return job


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X Closet HTTP 冒烟")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--user", default="u_1")
    parser.add_argument("--plan-days", type=int, default=3)
    parser.add_argument("--max-items", type=int, default=5)
    args = parser.parse_args(argv)

    base = args.base.rstrip("/")
    headers = {"X-User-Id": args.user}

    with httpx.Client(timeout=30.0) as client:
        print("1) 健康检查与接口文档")
        health = client.get(f"{base}/healthz")
        check("GET /healthz", health.status_code == 200, health.text[:200])
        if health.status_code == 200:
            handlers = health.json().get("handlers", {})
            print(f"     handlers = {handlers}")

        spec = client.get(f"{base}/openapi.json").json()
        operations = sum(
            1
            for path, item in spec["paths"].items()
            if path.startswith("/api/v1/")
            for method in item
            if method in {"get", "post", "put", "patch", "delete"}
        )
        check("openapi 有 17 个业务操作", operations == 17, operations)

        print("2) 上传图片")
        upload = client.post(
            f"{base}/api/v1/images",
            headers=headers,
            files={"file": ("smoke.jpg", JPEG, "image/jpeg")},
        )
        check("POST /images -> 201", upload.status_code == 201, upload.text[:300])
        image = upload.json()["data"] if upload.status_code == 201 else {}
        if image:
            served = client.get(f"{base}{image['image_url']}")
            check("image_url 可访问", served.status_code == 200)
            check("字节一致", served.content == JPEG)

        if not image:
            print("\n上传失败，后续用例跳过")
            return 1

        print("3) 识别任务（202 + 轮询 + 幂等）")
        key = {"Idempotency-Key": f"smoke-{image['image_id']}"}
        submit = client.post(
            f"{base}/api/v1/garments:analyze",
            headers={**headers, **key},
            json={"image_id": image["image_id"]},
        )
        check("POST /garments:analyze -> 202", submit.status_code == 202, submit.text[:300])
        job_id = submit.json()["data"]["job_id"]
        job = poll(client, base, job_id, headers)
        check("任务 succeeded", job.get("status") == "succeeded", job.get("error"))
        if job.get("status") == "succeeded":
            check("result 含 image_id + tags", "tags" in job["result"])
            print(f"     tags = {job['result']['tags']}")

        replay = client.post(
            f"{base}/api/v1/garments:analyze",
            headers={**headers, **key},
            json={"image_id": image["image_id"]},
        )
        check(
            "同一 Idempotency-Key 复用同一任务",
            replay.json()["data"]["job_id"] == job_id,
        )

        print("4) 多日规划")
        days = [
            {
                "date": f"2026-12-{10 + index:02d}",
                "scene": ["commute", "casual", "business"][index % 3],
            }
            for index in range(args.plan_days)
        ]
        body = {
            "city": "上海",
            "days": days,
            "max_items": args.max_items,
        }
        plan = client.post(
            f"{base}/api/v1/plans",
            headers={**headers, "Idempotency-Key": "smoke-plan"},
            json=body,
        )
        check("POST /plans -> 202", plan.status_code == 202, plan.text[:300])
        if plan.status_code == 202:
            plan_job = poll(client, base, plan.json()["data"]["job_id"], headers)
            status = plan_job.get("status")
            if status == "failed":
                code = plan_job.get("error", {}).get("code")
                # 空衣橱是合法失败：说明错误链路通了，不算脚本失败
                check(
                    f"空衣橱时返回明确错误码（{code}）",
                    code in {"WARDROBE_EMPTY", "PLAN_CONSTRAINT_UNSATISFIED"},
                    plan_job.get("error"),
                )
            else:
                result = plan_job["result"]
                packing = result["packing_garment_ids"]
                check("规划 succeeded", status == "succeeded", plan_job.get("error"))
                check("每日都有搭配", len(result["days"]) == len(days))
                check(
                    f"打包件数 <= {args.max_items}",
                    len(packing) <= args.max_items,
                    len(packing),
                )

        print("5) 错误分支")
        unauthorized = client.get(f"{base}/api/v1/garments")
        check("缺 X-User-Id -> 401", unauthorized.status_code == 401)
        check(
            "错误包装带 error.code",
            unauthorized.json().get("error", {}).get("code") == "UNAUTHORIZED",
        )
        not_found = client.get(f"{base}/api/v1/nope", headers=headers)
        check("未知路径 -> 404", not_found.status_code == 404)
        invalid = client.post(
            f"{base}/api/v1/plans",
            headers={**headers, "Idempotency-Key": "smoke-bad"},
            json={"city": "上海", "days": [], "max_items": 3},
        )
        check("空 days -> 422", invalid.status_code == 422)

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
