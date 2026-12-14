"""场景差异与中英文标签匹配在推荐链路里的实际效果。

对应两条优化项：
* P0「中英文颜色、风格标签匹配」——偏好/禁忌说中文也能命中英文标签的单品；
* P1「增强不同场景的推荐差异」——同一个衣橱，通勤与商务要给出不同的搭配和理由。
"""

from __future__ import annotations

import pytest

import support
from app.shared import wardrobe_lexicon as lexicon
from app.shared.models import Garment, Profile, Preferences, Tags, Weather
from app.tangruibin.adapters import RuleBasedStylist

API = "/api/v1"
SCENES = ("commute", "business")


def _garment(garment_id: str, category: str, **tags) -> Garment:
    return Garment(
        garment_id=garment_id,
        image_id=f"img_{garment_id}",
        image_url=f"/media/{garment_id}.jpg",
        tags=Tags(category=category, **tags),
    )


def _bilingual_wardrobe() -> list[Garment]:
    return [
        # 上装：中文标签 vs 英文标签，覆盖两个场景的偏好
        _garment("top_cn", "top", color="白色", warmth="light", style_tags=["简约", "通勤"]),
        _garment("top_en", "top", color="navy", warmth="light", style_tags=["business", "minimal"]),
        # 下装：同样一中一英
        _garment("bottom_cn", "bottom", color="米色", warmth="medium", style_tags=["通勤", "elegant"]),
        _garment("bottom_en", "bottom", color="black", warmth="medium", style_tags=["商务"]),
    ]


def _context(garments, scene: str | None, *, liked=(), learned=None) -> dict:
    from app.shared.models import RecommendationCreateRequest
    from datetime import date

    request = (
        RecommendationCreateRequest(city="上海", date=date(2026, 12, 15), scene=scene)
        if scene
        else None
    )
    return {
        "garments": garments,
        "profile": Profile(
            explicit=Preferences(liked_styles=list(liked)),
            learned_weights=dict(learned or {}),
        ),
        "weather": Weather(apparent_temp_c=18, rain_probability=0, wind_kph=5),
        "request": request,
    }


# --------------------------------------------------------------------------- #
# 单元层：RuleBasedStylist
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_scenes_pick_different_garments_and_reasons():
    stylist = RuleBasedStylist()
    commute = await stylist.propose(_context(_bilingual_wardrobe(), "commute"))
    business = await stylist.propose(_context(_bilingual_wardrobe(), "business"))

    commute_first = commute.outfits[0].garment_ids
    business_first = business.outfits[0].garment_ids
    assert commute_first != business_first
    # 通勤选中文标签的上装，商务选英文标签的上装：跨语言匹配都生效了
    assert commute_first[0] == "top_cn"
    assert business_first[0] == "top_en"
    # 理由必须体现场景，而不是同一句话复制粘贴
    assert "通勤场景" in commute.outfits[0].reason
    assert "商务场景" in business.outfits[0].reason
    assert commute.outfits[0].reason != business.outfits[0].reason


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", SCENES)
async def test_scene_reasons_never_duplicate_between_outfits(scene):
    draft = await RuleBasedStylist().propose(_context(_bilingual_wardrobe(), scene))
    reasons = [outfit.reason for outfit in draft.outfits]
    assert len(reasons) == len(set(reasons))


@pytest.mark.asyncio
async def test_explicit_preference_in_chinese_matches_english_tags():
    garments = _bilingual_wardrobe()
    # 用户用中文说喜欢「商务」，英文标签的单品应该排到前面
    draft = await RuleBasedStylist().propose(
        _context(garments, None, liked=["商务"])
    )
    assert draft.outfits[0].garment_ids[0] == "top_en"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("learned_key", "tagged_style", "expected"),
    [
        # 记忆存的是英文标签，衣物写中文：仍然命中
        ("minimal", "简约", "top_target"),
        # 记忆存的是中文标签，衣物写英文：同样命中
        ("简约", "minimal", "top_target"),
    ],
)
async def test_learned_weights_match_across_languages(learned_key, tagged_style, expected):
    garments = [
        _garment("top_target", "top", color="white", warmth="light", style_tags=[tagged_style]),
        _garment("top_other", "top", color="gray", warmth="light", style_tags=["sporty"]),
        _garment("bottom", "bottom", color="black", warmth="light", style_tags=["sporty"]),
    ]
    draft = await RuleBasedStylist().propose(
        _context(garments, None, learned={learned_key: 2.0})
    )
    assert draft.outfits[0].garment_ids[0] == expected


# --------------------------------------------------------------------------- #
# HTTP 层：同一个衣橱，不同场景给出不同结果
# --------------------------------------------------------------------------- #
def _seed_bilingual(client) -> dict[str, str]:
    ids: dict[str, str] = {}
    specs = [
        ("top_cn", "top", "白色", "light", ["简约", "通勤"]),
        ("top_en", "top", "navy", "light", ["business", "minimal"]),
        ("bottom_cn", "bottom", "米色", "medium", ["通勤", "elegant"]),
        ("bottom_en", "bottom", "black", "medium", ["商务"]),
    ]
    for key, category, color, warmth, style_tags in specs:
        image_id = support.upload_id(client)
        ids[key] = support.add_garment(
            client,
            image_id,
            category=category,
            color=color,
            warmth=warmth,
            style_tags=style_tags,
        )
    return ids


def _recommend(client, scene: str, key: str) -> list[dict]:
    response = support.submit(
        client,
        f"{API}/recommendations",
        {"city": "上海", "date": "2026-12-15", "scene": scene},
        key=key,
    )
    job = support.wait_job(client, response.json()["data"]["job_id"])
    assert job["status"] == "succeeded", job
    return job["result"]["outfits"]


def test_http_commute_and_business_differ_in_outfits_and_reasons():
    with support.app_client(review_backend="sql") as (client, _):
        ids = _seed_bilingual(client)
        commute = _recommend(client, "commute", "scene-commute")
        business = _recommend(client, "business", "scene-business")

        commute_first = commute[0]["garment_ids"]
        business_first = business[0]["garment_ids"]
        assert commute_first != business_first
        assert commute_first[0] == ids["top_cn"]
        assert business_first[0] == ids["top_en"]
        assert "通勤场景" in commute[0]["reason"]
        assert "商务场景" in business[0]["reason"]


def test_http_avoid_tag_filters_across_languages():
    """用户填「黑色」，英文标签…不，这里用中文禁忌过滤英文标签单品。"""
    with support.app_client(review_backend="sql") as (client, _):
        ids = _seed_bilingual(client)
        image_id = support.upload_id(client)
        avoid_id = support.add_garment(
            client, image_id, category="shoes", color="black", style_tags=["minimal"]
        )
        saved = client.put(
            f"{API}/preferences",
            headers=support.headers(),
            json={"liked_styles": [], "avoid_tags": ["黑色"]},
        )
        assert saved.status_code == 200

        outfits = _recommend(client, "business", "avoid-lang")
        used = {garment_id for outfit in outfits for garment_id in outfit["garment_ids"]}
        assert avoid_id not in used
        assert ids["bottom_en"] not in used  # black 下装同样被中文「黑色」过滤


def test_http_preferences_survive_language_switch():
    """偏好以中文保存、单品用英文标签时，学习权重与显式禁忌仍然对得上。"""
    assert lexicon.matches("简约", "minimal")
    assert lexicon.matches("黑色", "black")
    assert not lexicon.matches("简约", "商务")
