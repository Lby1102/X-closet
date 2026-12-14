"""中英文颜色 / 风格标签归一化（``app.shared.wardrobe_lexicon``）。

背景：衣橱里中英文标签混用，旧的精确比较让「喜欢简约」匹配不到 ``minimal``、
「不要白色」过滤不掉 ``white``，个性化推荐因此失真。
"""

from __future__ import annotations

import pytest

from app.shared import wardrobe_lexicon as lexicon


# --------------------------------------------------------------------------- #
# 规范化与匹配
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("白色", "white"),
        ("white", "纯白"),
        ("黑色", "black"),
        ("藏青", "navy"),
        ("米色", "beige"),
        ("简约", "minimal"),
        ("极简", "minimalist"),
        ("通勤", "commute"),
        ("商务", "business"),
        ("休闲", "casual"),
        ("复古", "vintage"),
        ("  White  ", "WHITE"),
        ("off-white", "off white"),
    ],
)
def test_synonyms_score_full_match(left, right):
    assert lexicon.match_score(left, right) == 1.0
    assert lexicon.matches(left, right) is True


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("藏青", "蓝色"),      # navy 属于蓝色系
        ("牛仔蓝", "蓝色"),
        ("军绿", "绿色"),
        ("米色", "棕色"),
        ("通勤", "商务"),      # 同属 workwear
        ("极简", "优雅"),      # 同属 classic
    ],
)
def test_same_family_scores_partial(left, right):
    assert lexicon.match_score(left, right) == 0.5


@pytest.mark.parametrize(("left", "right"), [("白色", "黑色"), ("简约", "街头"), ("白色", "简约")])
def test_unrelated_tags_do_not_match(left, right):
    assert lexicon.match_score(left, right) == 0.0
    assert lexicon.matches(left, right) is False


def test_color_and_style_with_same_spelling_do_not_cross_match():
    """``denim`` 既是颜色也是图案，但跨 kind 不算匹配。"""
    assert lexicon.canonical_id("牛仔") == "denim"
    assert lexicon.match_score("牛仔", "牛仔") == 1.0
    # 颜色「白」不会因为风格里也有同名写法而被误判
    assert lexicon.match_score("white", "minimal") == 0.0
    # 颜色与风格同名不同义：``white`` 与 ``黑色`` 无关
    assert lexicon.match_score("white", "black") == 0.0


def test_unknown_tags_fall_back_to_string_comparison():
    assert lexicon.match_score("clean", "clean") == 1.0
    assert lexicon.match_score("oversized knit", "oversized") == 0.5
    assert lexicon.match_score("clean", "minimal") == 0.0


def test_normalize_handles_enum_and_whitespace():
    from app.shared.models import Category, Warmth

    assert lexicon.normalize_tag(Warmth.light) == "light"
    assert lexicon.normalize_tag(Category.top) == "top"
    assert lexicon.normalize_tag("  白 色  ") == "白 色"


# --------------------------------------------------------------------------- #
# 单品表面标签与权重折算
# --------------------------------------------------------------------------- #
def _tags(**kwargs):
    from app.shared.models import Tags

    base = {"category": "top", "color": "white"}
    base.update(kwargs)
    return Tags(**base)


def test_garment_surfaces_include_style_color_pattern_fit():
    surfaces = lexicon.garment_surfaces(
        _tags(color="白色", pattern="条纹", fit="宽松", style_tags=["简约", "通勤"])
    )
    assert surfaces == ["简约", "通勤", "白色", "条纹", "宽松"]


def test_weighted_preference_score_matches_across_languages():
    # 中文偏好 vs 英文标签
    assert lexicon.weighted_preference_score({"简约": 2.0}, ["minimal"]) == 2.0
    # 英文偏好 vs 中文标签
    assert lexicon.weighted_preference_score({"minimal": 2.0}, ["简约"]) == 2.0
    # 负权重（dislike）同样生效
    assert lexicon.weighted_preference_score({"minimal": -2.0}, ["简约"]) == -2.0


def test_weighted_preference_score_counts_each_key_once():
    """同一个词写在多个属性上时只计一次，避免重复加分。"""
    surfaces = ["minimal", "minimal", "minimal", "minimal"]
    assert lexicon.weighted_preference_score({"minimal": 1.0}, surfaces) == 1.0


# --------------------------------------------------------------------------- #
# 场景亲和
# --------------------------------------------------------------------------- #
def test_scene_affinity_prefers_matching_style():
    assert lexicon.scene_affinity(["commute", "minimal"], "commute") > 0
    assert lexicon.scene_affinity(["business", "formal"], "business") > 0
    # 商务场景回避过于休闲的风格
    assert lexicon.scene_affinity(["sporty"], "business") < 0
    # 未知场景不参与排序
    assert lexicon.scene_affinity(["commute"], None) == 0.0
    assert lexicon.scene_affinity(["commute"], "unknown") == 0.0


def test_scene_affinity_does_not_double_count_duplicate_surfaces():
    """``["minimal", "简约"]`` 是同一个概念，只应加一次分。"""
    assert lexicon.scene_affinity(["minimal"], "commute") == lexicon.scene_affinity(
        ["minimal", "简约"], "commute"
    )


def test_scene_label_and_display_helpers():
    assert lexicon.scene_label("commute") == "通勤"
    assert lexicon.scene_label("business") == "商务"
    assert lexicon.color_display("white") == "白色"
    assert lexicon.color_display("藏青") == "藏青"
    assert lexicon.category_display("outerwear") == "外套"
    assert lexicon.style_display("minimal") == "简约"


def test_matches_any_and_count_matches():
    surfaces = ["minimal", "commute", "白色"]
    assert lexicon.matches_any(surfaces, ["极简"]) is True
    assert lexicon.matches_any(surfaces, ["neon"]) is False
    assert lexicon.matches_any(surfaces, []) is False
    assert lexicon.count_matches(["简约", "通勤"], surfaces) == 2.0
    assert lexicon.count_matches(["neon"], surfaces) == 0.0
