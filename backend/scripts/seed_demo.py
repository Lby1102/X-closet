"""生成一套演示数据：上传 6 张图 + 入库 6 件衣服 + 写入偏好。

    cd backend
    python scripts/seed_demo.py --user u_1

它会直接调用真实服务（``app.guozijun.bootstrap``），因此跑完之后
``POST /plans``、``POST /recommendations`` 都能直接出结果，方便给组里演示 04 的验收行。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.config import Settings  # noqa: E402
from app.db import repositories as repo  # noqa: E402
from app.guozijun.bootstrap import build_services  # noqa: E402
from app.shared.models import Tags  # noqa: E402

#: 最小合法 JPEG（本项目的上传只按文件头判格式）
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 256 + b"\xff\xd9"

DEMO_GARMENTS: list[dict] = [
    {"category": "top", "color": "white", "fit": "regular", "warmth": "light", "style_tags": ["minimal", "commute"]},
    {"category": "top", "color": "navy", "fit": "regular", "warmth": "medium", "style_tags": ["business"]},
    {"category": "bottom", "color": "black", "fit": "straight", "warmth": "light", "style_tags": ["minimal"]},
    {"category": "bottom", "color": "beige", "fit": "wide", "warmth": "medium", "style_tags": ["casual"]},
    {"category": "shoes", "color": "white", "warmth": "light", "style_tags": ["casual"]},
    {"category": "outerwear", "color": "olive", "warmth": "warm", "style_tags": ["commute"]},
]


async def seed(user_id: str, settings: Settings) -> None:
    services = build_services(settings)
    try:
        created = []
        for spec in DEMO_GARMENTS:
            image = await services.images.add(user_id, JPEG)
            tags = Tags(**spec)
            garment = repo.create_garment(
                services.db, user_id, image.image_id, image.image_url, tags
            )
            created.append(garment)

        repo.put_preferences(
            services.db, user_id, liked_styles=["minimal", "commute"], avoid_tags=["neon"]
        )

        print(f"用户 {user_id}：写入 {len(created)} 件单品 + 偏好")
        for garment in created:
            warmth = garment.tags.warmth.value if garment.tags.warmth else "-"
            print(
                f"  {garment.garment_id}  {garment.tags.category.value:9s} "
                f"{garment.tags.color:6s} warmth={warmth}"
            )
        print("\n下一步：POST /api/v1/plans 或 POST /api/v1/recommendations")
    finally:
        services.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X Closet 演示数据")
    parser.add_argument("--user", default="u_1")
    parser.add_argument("--weather", default="hot", choices=["hot", "rain", ""])
    args = parser.parse_args(argv)

    settings = Settings(weather_fixtures=args.weather)
    print(f"数据库：{settings.resolved_database_url}")
    print(f"图片目录：{settings.resolved_media_root}")
    asyncio.run(seed(args.user, settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
