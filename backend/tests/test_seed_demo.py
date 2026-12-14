"""演示 / 评测数据（``backend/scripts/seed_demo.py``）。

对应 P2「扩充真实服装测试数据」：原来只有 6 件英文标签的占位衣物，
既体现不出场景差异，也没法验证中英文标签匹配。
"""

from __future__ import annotations

import asyncio
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image as PillowImage

import support
from app.shared import wardrobe_lexicon as lexicon
from app.shared.models import Category

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from seed_demo import (  # noqa: E402
    DEFAULT_PERSONA,
    DEMO_PERSONAS,
    GarmentSpec,
    generate_garment_image,
    persona_specs,
    seed,
)

API = "/api/v1"


# --------------------------------------------------------------------------- #
# 数据本身
# --------------------------------------------------------------------------- #
def test_default_persona_has_a_realistic_wardrobe():
    specs = persona_specs(DEFAULT_PERSONA)
    assert len(specs) >= 20, "演示衣橱至少要有 20 件，太少的样本体现不出推荐能力"
    counts: dict[str, int] = {}
    for spec in specs:
        counts[spec.category] = counts.get(spec.category, 0) + 1
    # 每个品类都要有足够的选择空间，否则场景差异无从体现
    assert counts.get("top", 0) >= 4
    assert counts.get("bottom", 0) >= 4
    assert counts.get("shoes", 0) >= 3
    assert counts.get("outerwear", 0) >= 3
    assert counts.get("dress", 0) >= 2


@pytest.mark.parametrize("persona", sorted(DEMO_PERSONAS))
def test_every_persona_tag_is_known_to_the_lexicon(persona):
    for spec in persona_specs(persona):
        assert lexicon.canonical_id(spec.color), f"{persona}: 未收录的颜色 {spec.color!r}"
        for style in spec.style_tags:
            assert lexicon.canonical_id(style), f"{persona}: 未收录的风格 {style!r}"
        assert spec.category in {item.value for item in Category}


@pytest.mark.parametrize("persona", sorted(DEMO_PERSONAS))
def test_personas_mix_chinese_and_english_style_tags(persona):
    tags = [tag for spec in persona_specs(persona) for tag in spec.style_tags]
    assert any(any("\u4e00" <= char <= "\u9fff" for char in tag) for tag in tags)
    assert any(tag.isascii() for tag in tags)


def test_every_persona_covers_all_three_scenes():
    """每个人设都要能配出通勤、商务、休闲三种风格的单品。"""
    for persona, config in DEMO_PERSONAS.items():
        touched: set[str] = set()
        for spec in config["garments"]:
            for style in spec.style_tags:
                canonical = lexicon.canonical_id(style)
                if canonical:
                    touched.add(canonical)
        assert {"minimal", "commute"} & touched, persona
        assert touched & {"casual", "sporty", "street"}, persona


# --------------------------------------------------------------------------- #
# 图片
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("category", ["top", "bottom", "dress", "shoes", "outerwear"])
def test_generated_images_are_decodable_jpegs(category):
    data = generate_garment_image(GarmentSpec(category, "navy", "medium", pattern="striped"))
    with PillowImage.open(BytesIO(data)) as image:
        image.load()
        assert image.format == "JPEG"
        assert image.size == (640, 640)
    # 项目上传只接受真正能解码的 JPEG/PNG
    from app.guozijun.images import validate_image

    assert validate_image(data, 50_000_000) == "image/jpeg"


# --------------------------------------------------------------------------- #
# 写入运行中的应用
# --------------------------------------------------------------------------- #
def test_seed_writes_wardrobe_and_drives_scene_specific_recommendations():
    with support.app_client(review_backend="sql") as (client, app):
        services = app.state.services
        created = asyncio.run(
            seed("u_1", app.state.settings, persona="office", services=services)
        )
        assert len(created) >= 20

        listed = client.get(f"{API}/garments", headers=support.headers()).json()["data"]["items"]
        assert len(listed) == len(created)

        preferences = client.get(f"{API}/preferences", headers=support.headers()).json()["data"]
        assert preferences["liked_styles"], "偏好也要一并写入，推荐才有依据"

        def recommend(scene: str) -> dict:
            response = support.submit(
                client,
                f"{API}/recommendations",
                {"city": "上海", "date": "2026-12-15", "scene": scene},
                key=f"seed-{scene}",
            )
            job = support.wait_job(client, response.json()["data"]["job_id"])
            assert job["status"] == "succeeded", job
            return job["result"]

        commute = recommend("commute")
        business = recommend("business")
        casual = recommend("casual")

        first_sets = {
            frozenset(commute["outfits"][0]["garment_ids"]),
            frozenset(business["outfits"][0]["garment_ids"]),
            frozenset(casual["outfits"][0]["garment_ids"]),
        }
        assert len(first_sets) == 3, "三个场景的首选搭配不应完全相同"
        reasons = {
            commute["outfits"][0]["reason"],
            business["outfits"][0]["reason"],
            casual["outfits"][0]["reason"],
        }
        assert len(reasons) == 3, "三个场景的推荐理由不应完全相同"


def test_seed_reset_clears_previous_wardrobe():
    with support.app_client(review_backend="sql") as (client, app):
        services = app.state.services
        first = asyncio.run(seed("u_1", app.state.settings, persona="campus", services=services))
        assert first
        second = asyncio.run(
            seed("u_1", app.state.settings, persona="office", reset=True, services=services)
        )
        listed = client.get(f"{API}/garments", headers=support.headers()).json()["data"]["items"]
        assert len(listed) == len(second)
        listed_ids = {item["garment_id"] for item in listed}
        assert not (listed_ids & {item.garment_id for item in first})
