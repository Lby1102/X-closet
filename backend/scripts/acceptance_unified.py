"""统一装配的验收脚本：三方（入库查询 / 推荐 / 复核）读同一件单品。

群里约定的口径（徐宇飞提、刘博远确认）：

    1. 新确认入库一件衣物后，入库查询、推荐、复核读到**同一个 garment_id**；
    2. 其他用户读不到，复核也不通过；
    3. 复核要留**实际调用记录**；
    4. 确认入库之前的图片，任何一方都看不到。

    python scripts/acceptance_unified.py
    python scripts/acceptance_unified.py --user u_1 --other u_2

退出码 0 = 全部通过。输出里带 request_id 与 review.calls，可直接贴到群里/PR。
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.shared.models import RecommendationDraft  # noqa: E402

_jpeg_buffer = io.BytesIO()
Image.new("RGB", (64, 64), (75, 110, 150)).save(_jpeg_buffer, format="JPEG")
JPEG = _jpeg_buffer.getvalue()

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  [OK]   {label}")
    else:
        FAILED += 1
        print(f"  [FAIL] {label}")  # A response body can contain a database error.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="统一装配验收")
    parser.add_argument("--user", default="u_1")
    parser.add_argument("--other", default="u_2")
    parser.add_argument("--weather", default="hot", choices=["hot", "rain", ""])
    parser.add_argument(
        "--database-url",
        default=os.environ.get("XCLOSET_ACCEPTANCE_DATABASE_URL", ""),
        help="默认用临时 SQLite；联合验证从 XCLOSET_ACCEPTANCE_DATABASE_URL 读取连接串",
    )
    parser.add_argument(
        "--media-root",
        default="",
        help="图片落地目录；默认临时目录",
    )
    args = parser.parse_args(argv)

    user, other = args.user, args.other
    headers = {"X-User-Id": user}
    other_headers = {"X-User-Id": other}

    tmp = Path(tempfile.mkdtemp(prefix="xcloset_accept_"))
    database_url = args.database_url or f"sqlite:///{(tmp / 'accept.db').as_posix()}"
    is_postgres = database_url.startswith("postgresql")
    settings = Settings(
        job_backend="inline",
        weather_fixtures=args.weather,
        database_url=database_url,
        media_root=args.media_root or str(tmp / "uploads"),
        preset_users=f"{user},{other}",
    )
    print("数据库类型：PostgreSQL" if is_postgres else "数据库类型：SQLite")
    if is_postgres:
        print("（PostgreSQL：表结构需先执行 alembic upgrade head，脚本不自动建表）")
    application = create_app(settings, start_worker=False)
    try:
        with TestClient(application) as client:
            services = application.state.services
            import asyncio

            print("0) 装配结果")
            health = client.get("/healthz").json()
            print(f"   handlers = {health['handlers']}")
            print(f"   assembly = {health['assembly']}")
            check("识别/记忆来自刘博远", health["handlers"].get("garment_analysis") == "liuboyuan")
            check("推荐来自唐睿彬", health["handlers"].get("recommendation") == "tangruibin")

            print("\n1) 上传 → 识别 → 确认入库")
            upload = client.post(
                "/api/v1/images",
                headers=headers,
                files={"file": ("a.jpg", JPEG, "image/jpeg")},
            )
            check("上传 201", upload.status_code == 201, upload.text[:200])
            image_id = upload.json()["data"]["image_id"]
            print(f"   image_id = {image_id}")

            before = client.get("/api/v1/garments", headers=headers).json()["data"]["items"]
            check("确认入库前衣橱为空（边界）", before == [], before)

            job = client.post(
                "/api/v1/garments:analyze",
                headers={**headers, "Idempotency-Key": f"accept-{image_id}"},
                json={"image_id": image_id},
            ).json()["data"]
            tags = _wait(client, headers, job["job_id"])["result"]["tags"]
            garment = client.post(
                "/api/v1/garments",
                headers=headers,
                json={"image_id": image_id, "tags": tags},
            )
            check("确认入库 201", garment.status_code == 201, garment.text[:200])
            garment_id = garment.json()["data"]["garment_id"]
            request_id = garment.json()["request_id"]
            print(f"   garment_id = {garment_id}  request_id = {request_id}")

            print("\n2) 入库查询 / 推荐 / 复核读到同一个 garment_id")
            listed = client.get("/api/v1/garments", headers=headers).json()["data"]["items"]
            check("入库查询只返回这一件", [item["garment_id"] for item in listed] == [garment_id])

            wardrobe_ids = [
                item.garment_id for item in asyncio.run(services.wardrobe.list(user))
            ]
            check("衣橱服务（推荐读的同一实例）看到同一件", wardrobe_ids == [garment_id])

            draft = RecommendationDraft(
                outfits=[{"garment_ids": [garment_id], "reason": "验收"}]
            )
            review = asyncio.run(services.review.check(user, draft, None, None))
            check("复核通过同一件", review.passed, [i.model_dump() for i in review.issues])
            check(
                "复核留了调用记录",
                bool(services.review.calls)
                and services.review.calls[-1]["garment_ids"] == [garment_id]
                and services.review.calls[-1]["user_id"] == user,
                services.review.calls[-1:],
            )

            print("\n3) 其他用户不可见、复核不通过")
            other_items = client.get("/api/v1/garments", headers=other_headers).json()["data"]["items"]
            check("其他用户查询为空", other_items == [], other_items)
            other_review = asyncio.run(services.review.check(other, draft, None, None))
            check("其他用户复核不通过", not other_review.passed)
            check(
                "复核记录里是另一个 user_id",
                services.review.calls[-1]["user_id"] == other,
                services.review.calls[-1:],
            )

            print("\n4) 推荐读到的是 SQL 衣橱")
            for index, category in enumerate(("top", "bottom", "shoes")):
                img = client.post(
                    "/api/v1/images",
                    headers=headers,
                    files={"file": (f"{index}.jpg", JPEG, "image/jpeg")},
                ).json()["data"]["image_id"]
                client.post(
                    "/api/v1/garments",
                    headers=headers,
                    json={
                        "image_id": img,
                        "tags": {"category": category, "color": "white", "warmth": "light"},
                    },
                )
            rec_job = client.post(
                "/api/v1/recommendations",
                headers={**headers, "Idempotency-Key": "accept-rec"},
                json={"city": "上海", "date": "2026-12-10", "scene": "commute"},
            ).json()["data"]
            rec = _wait(client, headers, rec_job["job_id"])
            if rec["status"] != "succeeded":
                check("推荐成功", False, rec.get("error"))
            else:
                used = {
                    garment_id
                    for outfit in rec["result"]["outfits"]
                    for garment_id in outfit["garment_ids"]
                }
                wardrobe = {
                    item["garment_id"]
                    for item in client.get("/api/v1/garments", headers=headers).json()["data"]["items"]
                }
                check("推荐只用了衣橱里的单品", used <= wardrobe, used - wardrobe)
                check(
                    "推荐结果触发了复核调用",
                    services.review.calls[-1]["passed"],
                    services.review.calls[-1:],
                )

            print("\n5) 复核调用记录（最近 3 条）")
            for call in services.review.calls[-3:]:
                print("   " + json.dumps(call, ensure_ascii=False))
    finally:
        application.state.services.close()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果：{PASSED} 通过 / {FAILED} 失败")
    return 0 if FAILED == 0 else 1


def _wait(client: TestClient, headers: dict[str, str], job_id: str, timeout: float = 15.0):
    import time

    deadline = time.time() + timeout
    job = client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["data"]
    while job["status"] in ("queued", "running") and time.time() < deadline:
        time.sleep(0.05)
        job = client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["data"]
    return job


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"统一验收失败：{type(exc).__name__}（不显示异常正文）")
        raise SystemExit(1) from None
