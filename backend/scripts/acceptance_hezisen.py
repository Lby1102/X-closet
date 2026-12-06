"""何梓森联调验收脚本（04 交付与联调）。

覆盖何梓森直接负责的最小验收场景，逐条打印结果与 ``request_id``，全绿退出 0，
有失败退出 1。可在 CI 或本机直接运行：

    cd backend
    python scripts/acceptance_hezisen.py

默认起一个隔离的进程内应用（SQLite + inline worker），不依赖外部服务。
每条用例都带 request_id，便于按 04 要求串联日志、定位问题。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.support import (  # noqa: E402  (sys.path 已插入 backend 根)
    HEADERS,
    app_client,
    headers,
    seed_wardrobe,
    submit,
    wait_job,
)

API = "/api/v1"
USER = "u_1"


def _idem(key: str) -> dict[str, str]:
    return headers(USER, **{"Idempotency-Key": key})


def _saved_outfit_id(client: Any) -> str:
    seed_wardrobe(client)
    job_id = submit(
        client,
        f"{API}/recommendations",
        {"city": "上海", "date": "2026-12-01", "scene": "commute"},
        key="acc-rec",
    ).json()["data"]["job_id"]
    job = wait_job(client, job_id)
    rec_id = job["result"]["recommendation_id"]
    rec = client.get(f"{API}/recommendations/{rec_id}", headers=HEADERS).json()["data"]
    return rec["outfits"][0]["outfit_id"]


def _rid(resp: Any) -> str:
    return resp.headers.get("x-request-id", "-")


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    with app_client() as (client, _):
        # 1. 偏好可保存与回查（02）
        payload = {"liked_styles": ["通勤"], "avoid_tags": ["荧光色"]}
        put = client.put(f"{API}/preferences", headers=HEADERS, json=payload)
        got = client.get(f"{API}/preferences", headers=HEADERS).json()["data"]
        results.append((
            "偏好保存与回查一致",
            put.status_code == 200 and put.json()["data"] == got == payload,
            _rid(put),
        ))

        outfit_id = _saved_outfit_id(client)

        # 2. 反馈幂等：同一 Idempotency-Key 只记一次（04 #5）
        fb = {"outfit_id": outfit_id, "action": "like"}
        first = client.post(f"{API}/feedback", headers=_idem("acc-same"), json=fb)
        again = client.post(f"{API}/feedback", headers=_idem("acc-same"), json=fb)
        da, db = first.json()["data"], again.json()["data"]
        results.append((
            "反馈幂等（同一键 feedback/memory 只记一次）",
            first.status_code == 201
            and da["feedback_id"] == db["feedback_id"]
            and da["memory_job_id"] == db["memory_job_id"],
            _rid(first),
        ))

        # 3. 反馈 → 记忆任务成功 → 新画像版本可见（04 #6）
        mem = wait_job(client, da["memory_job_id"])
        results.append((
            "反馈后记忆任务成功且 profile_version 可见",
            mem["status"] == "succeeded" and mem["result"]["profile_version"] >= 1,
            _rid(first),
        ))

        # 4. 长对话 / 口语请求：路由正确，缺条件补问（04 #8）
        clarify = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "帮我推荐一下"}
        ).json()["data"]
        recommend = client.post(f"{API}/assistant/route", headers=HEADERS, json={
            "text": "帮我推荐一下",
            "context": {"city": "上海", "date": "2026-12-01", "scene": "commute"},
        }).json()["data"]
        wardrobe = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "我想录入衣服"}
        ).json()["data"]
        ok = (
            clarify["action"] == "clarify" and "city" in clarify["missing_fields"]
            and recommend["action"] == "recommend" and not recommend["missing_fields"]
            and wardrobe["action"] == "wardrobe"
        )
        results.append(("意图路由：缺条件补问 + 正确分发", ok, "-"))

        # 5. 空数据 / 错误码：反馈不存在的搭配 → 404（04 #10）
        bad = client.post(
            f"{API}/feedback", headers=_idem("acc-bad"),
            json={"outfit_id": "nope", "action": "like"},
        )
        results.append(("反馈不存在的搭配返回 404 错误码", bad.status_code == 404, _rid(bad)))

    failed = 0
    for name, passed, request_id in results:
        tag = "PASS" if passed else "FAIL"
        print(f"[{tag}] {name}  request_id={request_id}")
        if not passed:
            failed += 1
    print(f"\n何梓森验收：{len(results) - failed}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
