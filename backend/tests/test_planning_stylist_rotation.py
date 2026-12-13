"""Planning-only rotation must not change ordinary recommendations."""
from types import SimpleNamespace

import pytest

from app.tangruibin.adapters import RuleBasedStylist


def make_context():
    garments = [
        SimpleNamespace(
            garment_id=f"{category}_{index}",
            tags=SimpleNamespace(category=category, style_tags=[]),
        )
        for category in ("top", "bottom", "shoes", "outerwear")
        for index in range(3)
    ]
    return {
        "garments": garments,
        "profile": SimpleNamespace(explicit=SimpleNamespace(liked_styles=[])),
        "weather": SimpleNamespace(apparent_temp_c=25),
    }


@pytest.mark.asyncio
async def test_ordinary_recommendation_preserves_two_pairings_without_shoes():
    draft = await RuleBasedStylist().propose(make_context())
    assert [outfit.garment_ids for outfit in draft.outfits] == [
        ["top_0", "bottom_0"], ["top_2", "bottom_2"],
    ]


@pytest.mark.asyncio
async def test_planning_rotates_all_three_categories_and_wraps():
    stylist = RuleBasedStylist()
    for day_index in range(4):
        context = make_context()
        context["day_index"] = day_index
        draft = await stylist.propose(context)
        index = day_index % 3
        assert len(draft.outfits) == 1
        assert draft.outfits[0].garment_ids == [
            f"top_{index}", f"bottom_{index}", f"shoes_{index}",
        ]


@pytest.mark.asyncio
async def test_planning_cold_weather_keeps_coat_and_explains_it():
    context = make_context()
    context["day_index"] = 1
    context["weather"].apparent_temp_c = 9.5
    draft = await RuleBasedStylist().propose(context)
    assert draft.outfits[0].garment_ids == [
        "top_1", "bottom_1", "shoes_1", "outerwear_0",
    ]
    assert "外套" in draft.outfits[0].reason


@pytest.mark.asyncio
async def test_planning_rotation_respects_reviewer_exclusions():
    context = make_context()
    context["day_index"] = 0
    draft = await RuleBasedStylist().propose(
        context, [{"garment_id": "top_0"}, {"garment_id": "shoes_0"}]
    )
    assert draft.outfits[0].garment_ids == ["top_1", "bottom_0", "shoes_1"]
