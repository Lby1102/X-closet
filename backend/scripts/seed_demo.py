"""生成一套**可演示、可评测**的衣橱数据（多场景、中英双语标签）。

    cd backend
    python scripts/seed_demo.py --user u_demo --persona office
    python scripts/seed_demo.py --user u_demo --persona campus --reset

为什么需要它
============
原来只有 6 件英文标签的占位衣物，既体现不出「通勤 / 商务 / 休闲」的差异，
也没法验证中英文标签匹配。本脚本按 5 个品类生成 24 件**颜色、厚度、风格都
真实可搭**的单品，并同时写入中英文风格标签：

* 每个场景（commute / business / casual）都能配出完整搭配，且**互不相同**；
* 颜色与风格同时出现两种语言（``white``/``白色``、``minimal``/``简约``），
  正好覆盖 :mod:`app.shared.wardrobe_lexicon` 的归一化逻辑；
* 图片是 Pillow 现场绘制的平铺图（按真实色值与品类轮廓），前端看起来像
  一组服装照片，而不是几个色块。

脚本直接调用真实服务（``app.guozijun.bootstrap``），因此跑完之后
``POST /recommendations``、``POST /plans`` 都能立刻出结果。
"""

from __future__ import annotations

import argparse
import asyncio
import colorsys
import sys
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable, Sequence

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from PIL import Image as PillowImage  # noqa: E402
from PIL import ImageDraw  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db import repositories as repo  # noqa: E402
from app.guozijun.bootstrap import build_services  # noqa: E402
from app.shared import wardrobe_lexicon as lexicon  # noqa: E402
from app.shared.models import Tags  # noqa: E402

__all__ = [
    "DEMO_PERSONAS",
    "GarmentSpec",
    "generate_garment_image",
    "main",
    "persona_specs",
    "seed",
]

#: 词表里的规范颜色 -> 平铺图 RGB。色值取常见面料观感，不是纯饱和色。
_COLOR_RGB: dict[str, tuple[int, int, int]] = {
    "black": (38, 38, 42),
    "white": (240, 238, 233),
    "gray": (140, 142, 146),
    "beige": (214, 197, 168),
    "brown": (120, 86, 62),
    "navy": (38, 52, 84),
    "blue": (86, 126, 176),
    "denim": (74, 100, 138),
    "olive": (94, 102, 66),
    "green": (96, 140, 96),
    "red": (154, 58, 58),
    "pink": (222, 170, 176),
    "purple": (122, 96, 150),
    "yellow": (216, 188, 108),
    "orange": (204, 132, 78),
}

_BACKGROUND = (246, 244, 240)
_OUTLINE = (198, 193, 184)


class GarmentSpec:
    """一件演示单品：标签 + 平铺图参数。"""

    __slots__ = ("category", "color", "fit", "pattern", "style_tags", "warmth")

    def __init__(
        self,
        category: str,
        color: str,
        warmth: str = "light",
        *,
        pattern: str | None = "solid",
        fit: str = "regular",
        style_tags: Sequence[str] = (),
    ) -> None:
        self.category = category
        self.color = color
        self.warmth = warmth
        self.pattern = pattern
        self.fit = fit
        self.style_tags = list(style_tags)

    def tags(self) -> Tags:
        return Tags(
            category=self.category,
            color=self.color,
            pattern=self.pattern,
            fit=self.fit,
            warmth=self.warmth,
            style_tags=list(self.style_tags),
        )

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"GarmentSpec({self.category}, {self.color}, {self.style_tags})"


# --------------------------------------------------------------------------- #
# 三个场景人设：每人都能配出通勤 / 商务 / 休闲三套不同搭配
# --------------------------------------------------------------------------- #
_OFFICE: tuple[GarmentSpec, ...] = (
    # 上装
    GarmentSpec("top", "white", "light", fit="regular", style_tags=["minimal", "commute", "简约", "通勤"]),
    GarmentSpec("top", "navy", "medium", fit="regular", style_tags=["business", "minimal", "商务"]),
    GarmentSpec("top", "white", "light", pattern="striped", style_tags=["casual", "japanese", "休闲"]),
    GarmentSpec("top", "gray", "light", fit="loose", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("top", "black", "warm", fit="slim", style_tags=["minimal", "business", "简约"]),
    GarmentSpec("top", "beige", "medium", fit="regular", style_tags=["elegant", "commute", "优雅", "通勤"]),
    # 下装
    GarmentSpec("bottom", "black", "light", fit="straight", style_tags=["business", "minimal", "商务"]),
    GarmentSpec("bottom", "beige", "medium", fit="wide", style_tags=["commute", "elegant", "通勤", "优雅"]),
    GarmentSpec("bottom", "denim", "medium", fit="straight", style_tags=["casual", "retro", "休闲"]),
    GarmentSpec("bottom", "gray", "light", fit="loose", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("bottom", "navy", "medium", fit="regular", style_tags=["business", "formal", "商务"]),
    # 连衣裙
    GarmentSpec("dress", "black", "medium", fit="regular", style_tags=["elegant", "business", "优雅", "商务"]),
    GarmentSpec("dress", "navy", "medium", fit="slim", style_tags=["minimal", "commute", "简约", "通勤"]),
    GarmentSpec("dress", "white", "light", pattern="floral", style_tags=["sweet", "casual", "甜美", "休闲"]),
    # 鞋履
    GarmentSpec("shoes", "white", "light", style_tags=["casual", "sporty", "休闲"]),
    GarmentSpec("shoes", "black", "medium", style_tags=["business", "formal", "商务"]),
    GarmentSpec("shoes", "beige", "medium", style_tags=["commute", "minimal", "通勤"]),
    GarmentSpec("shoes", "brown", "warm", style_tags=["retro", "casual", "复古"]),
    # 外套
    GarmentSpec("outerwear", "beige", "medium", style_tags=["commute", "elegant", "通勤", "优雅"]),
    GarmentSpec("outerwear", "navy", "medium", fit="slim", style_tags=["business", "formal", "商务"]),
    GarmentSpec("outerwear", "olive", "medium", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("outerwear", "black", "warm", fit="loose", style_tags=["commute", "minimal", "通勤"]),
    GarmentSpec("outerwear", "gray", "light", style_tags=["casual", "japanese", "休闲"]),
    GarmentSpec("outerwear", "pink", "medium", style_tags=["sweet", "elegant", "甜美"]),
)

_CAMPUS: tuple[GarmentSpec, ...] = (
    GarmentSpec("top", "white", "light", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("top", "blue", "light", fit="loose", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("top", "pink", "light", fit="loose", style_tags=["sweet", "casual", "甜美"]),
    GarmentSpec("top", "black", "medium", style_tags=["street", "casual", "街头"]),
    GarmentSpec("top", "green", "light", style_tags=["sporty", "casual", "运动"]),
    GarmentSpec("top", "white", "medium", pattern="print", style_tags=["artsy", "casual", "文艺"]),
    GarmentSpec("bottom", "denim", "medium", fit="wide", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("bottom", "black", "light", fit="slim", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("bottom", "gray", "light", fit="loose", style_tags=["sporty", "casual", "运动"]),
    GarmentSpec("bottom", "beige", "light", fit="regular", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("bottom", "blue", "medium", fit="straight", style_tags=["retro", "casual", "复古"]),
    GarmentSpec("dress", "white", "light", pattern="floral", style_tags=["sweet", "boho", "甜美"]),
    GarmentSpec("dress", "black", "light", fit="slim", style_tags=["street", "casual", "街头"]),
    GarmentSpec("shoes", "white", "light", style_tags=["casual", "sporty", "休闲"]),
    GarmentSpec("shoes", "black", "light", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("shoes", "blue", "medium", style_tags=["sporty", "casual", "运动"]),
    GarmentSpec("shoes", "beige", "light", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("outerwear", "olive", "medium", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("outerwear", "blue", "medium", style_tags=["denim", "casual", "休闲"]),
    GarmentSpec("outerwear", "black", "warm", fit="loose", style_tags=["street", "casual", "街头"]),
    GarmentSpec("outerwear", "gray", "light", style_tags=["casual", "minimal", "休闲"]),
)

_TRAVELER: tuple[GarmentSpec, ...] = (
    GarmentSpec("top", "white", "light", pattern="striped", style_tags=["casual", "boho", "休闲"]),
    GarmentSpec("top", "beige", "light", fit="loose", style_tags=["boho", "casual", "度假"]),
    GarmentSpec("top", "blue", "light", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("top", "green", "light", style_tags=["sporty", "casual", "运动"]),
    GarmentSpec("top", "black", "medium", style_tags=["elegant", "commute", "优雅"]),
    GarmentSpec("bottom", "beige", "light", fit="wide", style_tags=["boho", "casual", "度假"]),
    GarmentSpec("bottom", "denim", "medium", fit="straight", style_tags=["casual", "retro", "休闲"]),
    GarmentSpec("bottom", "white", "light", fit="regular", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("bottom", "black", "medium", fit="straight", style_tags=["elegant", "business", "优雅"]),
    GarmentSpec("dress", "white", "light", pattern="floral", style_tags=["boho", "sweet", "度假"]),
    GarmentSpec("dress", "beige", "light", style_tags=["boho", "casual", "度假"]),
    GarmentSpec("shoes", "white", "light", style_tags=["casual", "sporty", "休闲"]),
    GarmentSpec("shoes", "brown", "warm", style_tags=["retro", "casual", "复古"]),
    GarmentSpec("shoes", "beige", "light", style_tags=["casual", "minimal", "休闲"]),
    GarmentSpec("outerwear", "olive", "medium", style_tags=["casual", "street", "休闲"]),
    GarmentSpec("outerwear", "beige", "medium", style_tags=["commute", "elegant", "通勤"]),
    GarmentSpec("outerwear", "denim", "medium", style_tags=["denim", "casual", "休闲"]),
    GarmentSpec("outerwear", "black", "warm", style_tags=["minimal", "commute", "简约"]),
)

#: 人设 -> (单品列表, 显式偏好)。显式偏好故意**中英混排**，用来验证标签归一化。
#: 显式偏好只写「一个概念」（例如 简约 + minimal 是同一个概念），这样语义上
#: 等价的单品会打平，场景亲和才有机会决定选哪一件 —— 正好演示 P1 的场景差异。
DEMO_PERSONAS: dict[str, dict[str, Any]] = {
    "office": {
        "label": "通勤职场",
        "garments": _OFFICE,
        "liked_styles": ["简约", "minimal"],
        "avoid_tags": ["neon", "荧光色"],
    },
    "campus": {
        "label": "校园休闲",
        "garments": _CAMPUS,
        "liked_styles": ["休闲", "casual"],
        "avoid_tags": ["formal", "正装"],
    },
    "traveler": {
        "label": "旅行度假",
        "garments": _TRAVELER,
        "liked_styles": ["度假", "boho"],
        "avoid_tags": ["business", "商务"],
    },
}

DEFAULT_PERSONA = "office"


def persona_specs(persona: str) -> tuple[GarmentSpec, ...]:
    """取某人设的单品定义；未知人设报错并列出可选值。"""
    key = (persona or DEFAULT_PERSONA).strip().lower()
    if key not in DEMO_PERSONAS:
        raise SystemExit(f"未知人设 {persona!r}，可选：{', '.join(sorted(DEMO_PERSONAS))}")
    return DEMO_PERSONAS[key]["garments"]


# --------------------------------------------------------------------------- #
# 平铺图生成
# --------------------------------------------------------------------------- #
def _shade(color: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    r, g, b = (value / 255 for value in color)
    h, lightness, s = colorsys.rgb_to_hls(r, g, b)
    lightness = max(0.0, min(1.0, lightness * factor))
    return tuple(int(round(value * 255)) for value in colorsys.hls_to_rgb(h, lightness, s))  # type: ignore[return-value]


def _draw_pattern(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], pattern: str | None,
                  color: tuple[int, int, int]) -> None:
    """在裁剪区域内画简单的条纹/格纹/印花纹理。"""
    if pattern in (None, "solid", "纯色"):
        return
    light = _shade(color, 1.25)
    x0, y0, x1, y1 = box
    if pattern in ("striped", "条纹"):
        step = 34
        for x in range(x0, x1, step):
            draw.rectangle([x, y0, min(x + 12, x1), y1], fill=light)
    elif pattern in ("plaid", "格子", "格纹"):
        step = 42
        for x in range(x0, x1, step):
            draw.rectangle([x, y0, min(x + 10, x1), y1], fill=light)
        for y in range(y0, y1, step):
            draw.rectangle([x0, y, x1, min(y + 10, y1)], fill=light)
    elif pattern in ("floral", "碎花"):
        step = 56
        for x in range(x0 + 18, x1, step):
            for y in range(y0 + 20, y1, step):
                draw.ellipse([x - 9, y - 9, x + 9, y + 9], fill=light)
    else:  # print / 图案
        step = 48
        for x in range(x0 + 14, x1, step):
            draw.ellipse([x - 5, y0 + 14, x + 5, y0 + 24], fill=light)


def _shoe_polygon(origin_x: int, origin_y: int) -> list[tuple[int, int]]:
    """一只侧视运动鞋的轮廓（``origin_y`` 是鞋跟底部基准线）。"""
    return [
        (origin_x + 0, origin_y + 0),
        (origin_x + 6, origin_y - 52),
        (origin_x + 40, origin_y - 66),
        (origin_x + 112, origin_y - 66),
        (origin_x + 140, origin_y - 34),
        (origin_x + 196, origin_y - 12),
        (origin_x + 206, origin_y + 12),
        (origin_x + 188, origin_y + 26),
        (origin_x + 0, origin_y + 26),
    ]


def _silhouette(category: str, size: int) -> list[tuple[int, int]]:
    """按品类给出一个平铺轮廓（简单多边形，够像一件衣服）。"""
    center = size // 2
    if category == "top":
        return [
            (center - 150, 150), (center - 60, 110), (center, 100), (center + 60, 110),
            (center + 150, 150), (center + 190, 250), (center + 120, 275),
            (center + 105, 460), (center - 105, 460), (center - 120, 275),
            (center - 190, 250),
        ]
    if category == "outerwear":
        return [
            (center - 160, 150), (center - 55, 105), (center, 96), (center + 55, 105),
            (center + 160, 150), (center + 205, 300), (center + 145, 320),
            (center + 125, 500), (center - 125, 500), (center - 145, 320),
            (center - 205, 300),
        ]
    if category == "bottom":
        return [
            (center - 130, 130), (center + 130, 130), (center + 145, 250),
            (center + 60, 500), (center + 10, 500), (center, 250),
            (center - 10, 500), (center - 60, 500), (center - 145, 250),
        ]
    if category == "dress":
        return [
            (center - 110, 130), (center - 40, 112), (center, 106), (center + 40, 112),
            (center + 110, 130), (center + 90, 260), (center + 190, 500),
            (center - 190, 500), (center - 90, 260),
        ]
    if category == "shoes":
        # 侧视单鞋，居中摆放；调用方再复制一份做成一雙
        return _shoe_polygon(size // 2 - 103, 430)
    return [(center - 100, 150), (center + 100, 150), (center + 100, 450), (center - 100, 450)]


def generate_garment_image(spec: GarmentSpec, size: int = 640) -> bytes:
    """生成一张平铺图 JPEG（按品类轮廓 + 真实色值 + 纹理）。"""
    base = _COLOR_RGB.get(lexicon.canonical_id(spec.color) or "", (150, 150, 150))
    canvas = PillowImage.new("RGB", (size, size), _BACKGROUND)
    draw = ImageDraw.Draw(canvas)

    if spec.category == "shoes":
        # 一双鞋：左右两只，中间留一点缝
        mask = PillowImage.new("L", (size, size), 0)
        mask_draw = ImageDraw.Draw(mask)
        pairs = [_shoe_polygon(size // 2 - 218, 430), _shoe_polygon(size // 2 + 12, 430)]
        for points in pairs:
            draw.polygon(points, fill=base, outline=_OUTLINE)
            mask_draw.polygon(points, fill=255)
        texture = PillowImage.new("RGB", (size, size), base)
        _draw_pattern(ImageDraw.Draw(texture), (0, 0, size, size), spec.pattern, base)
        canvas.paste(texture, (0, 0), mask)
        sole = _shade(base, 1.35)
        for points in pairs:
            draw.polygon(points, outline=_OUTLINE)
            base_y = max(point[1] for point in points) - 8
            left = min(point[0] for point in points)
            right = max(point[0] for point in points)
            draw.rectangle([left + 4, base_y, right - 8, base_y + 8], fill=sole)
    else:
        points = _silhouette(spec.category, size)
        draw.polygon(points, fill=base, outline=_OUTLINE)
        # 纹理只落在轮廓的包围盒里，再用一张蒙版裁回衣服形状
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        if spec.pattern not in (None, "solid", "纯色"):
            texture = PillowImage.new("RGB", (size, size), base)
            texture_draw = ImageDraw.Draw(texture)
            _draw_pattern(texture_draw, (min(xs), min(ys), max(xs), max(ys)), spec.pattern, base)
            mask = PillowImage.new("L", (size, size), 0)
            ImageDraw.Draw(mask).polygon(points, fill=255)
            canvas.paste(texture, (0, 0), mask)
            ImageDraw.Draw(canvas).polygon(points, outline=_OUTLINE)

    buffer = BytesIO()
    canvas.save(buffer, format="JPEG", quality=88)
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# 写库
# --------------------------------------------------------------------------- #
def _clear_user_wardrobe(services: Any, user_id: str) -> int:
    """删除该用户的既往单品（``--reset`` 用），返回删除条数。"""
    from sqlalchemy import delete

    from app.db.models import GarmentRow

    with services.db.session() as session:
        result = session.execute(delete(GarmentRow).where(GarmentRow.user_id == str(user_id)))
        return int(result.rowcount or 0)


async def seed(
    user_id: str,
    settings: Settings,
    *,
    persona: str = DEFAULT_PERSONA,
    reset: bool = False,
    services: Any = None,
    specs: Iterable[GarmentSpec] | None = None,
) -> list[Any]:
    """写入一套演示衣橱；``services`` 可注入（测试直接复用运行中的应用）。

    返回创建的 :class:`app.shared.models.Garment` 列表。
    """
    own_services = services is None
    active = services if services is not None else build_services(settings)
    try:
        if reset:
            removed = _clear_user_wardrobe(active, user_id)
            print(f"已清空用户 {user_id} 的 {removed} 件旧单品")

        chosen = list(specs) if specs is not None else list(persona_specs(persona))
        created = []
        for spec in chosen:
            image = await active.images.add(user_id, generate_garment_image(spec))
            garment = repo.create_garment(
                active.db, user_id, image.image_id, image.image_url, spec.tags()
            )
            created.append(garment)

        profile = DEMO_PERSONAS.get((persona or DEFAULT_PERSONA).lower(), DEMO_PERSONAS[DEFAULT_PERSONA])
        repo.put_preferences(
            active.db,
            user_id,
            liked_styles=list(profile["liked_styles"]),
            avoid_tags=list(profile["avoid_tags"]),
        )

        print(f"用户 {user_id}（{profile['label']}）：写入 {len(created)} 件单品 + 偏好")
        by_category: dict[str, int] = {}
        for garment in created:
            category = garment.tags.category.value
            by_category[category] = by_category.get(category, 0) + 1
        summary = "、".join(
            f"{lexicon.category_display(name)} {count} 件" for name, count in by_category.items()
        )
        print(f"  {summary}")
        print(f"  显式偏好：喜欢 {profile['liked_styles']}，避免 {profile['avoid_tags']}")
        print("\n下一步：POST /api/v1/recommendations 或 POST /api/v1/plans")
        return created
    finally:
        if own_services:
            active.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X Closet 演示 / 评测数据")
    parser.add_argument("--user", default="u_demo", help="目标用户（前端默认 u_demo）")
    parser.add_argument(
        "--persona", default=DEFAULT_PERSONA, choices=sorted(DEMO_PERSONAS),
        help="人设：office 通勤职场 / campus 校园休闲 / traveler 旅行度假",
    )
    parser.add_argument("--weather", default="", choices=["", "hot", "rain"], help="天气夹具")
    parser.add_argument("--reset", action="store_true", help="先清空该用户已有单品")
    args = parser.parse_args(argv)

    settings = Settings(weather_fixtures=args.weather)
    print(f"数据库：{settings.resolved_database_url}")
    print(f"图片目录：{settings.resolved_media_root}")
    asyncio.run(seed(args.user, settings, persona=args.persona, reset=args.reset))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
