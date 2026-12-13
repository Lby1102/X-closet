"""Rule recommendations consume the same tag weights produced by feedback memory."""
from datetime import datetime, timezone

import pytest

import support
from app.liuboyuan.memory import FeedbackRecord, compute_learned_weights
from app.shared.models import Garment, Profile, Tags, Weather
from app.tangruibin.adapters import RuleBasedStylist


def make_context(categories=("top", "bottom")):
    return {
        "garments": [
            Garment(
                garment_id=f"{category}_{index}",
                image_id=f"image_{category}_{index}",
                image_url=f"/media/{category}_{index}.jpg",
                tags=Tags(category=category, color="white"),
            )
            for category in categories
            for index in range(3)
        ],
        "profile": Profile(),
        "weather": Weather(apparent_temp_c=25, rain_probability=0, wind_kph=2),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("attribute", ["style_tags", "color", "pattern", "fit"])
@pytest.mark.parametrize("action", ["like", "dislike"])
async def test_feedback_tag_weights_change_priority_by_matching_attribute(attribute, action):
    context = make_context()
    target = context["garments"][1 if action == "like" else 0]
    setattr(target.tags, attribute, ["  MiNiMal  "] if attribute == "style_tags" else "  MiNiMal  ")
    feedback = FeedbackRecord(
        feedback_id="feedback_test",
        user_id="u_1",
        outfit_id="outfit_test",
        action=action,
        style_tags=["  MiNiMal  "],
        created_at=datetime.now(timezone.utc),
    )
    context["profile"].learned_weights = compute_learned_weights([feedback])

    draft = await RuleBasedStylist().propose(context)

    assert set(context["profile"].learned_weights) == {"minimal"}
    assert draft.outfits[0].garment_ids[0] == "top_1"
    assert draft.outfits[1].garment_ids[0] == ("top_2" if action == "like" else "top_0")


@pytest.mark.asyncio
async def test_explicit_style_preference_precedes_opposing_learned_weights():
    context = make_context()
    context["garments"][0].tags.style_tags = ["commute"]
    context["garments"][1].tags.style_tags = ["minimal"]
    context["profile"].explicit.liked_styles = ["commute"]
    context["profile"].learned_weights = {"commute": -100.0, "minimal": 100.0}

    draft = await RuleBasedStylist().propose(context)

    assert draft.outfits[0].garment_ids[0] == "top_0"


@pytest.mark.asyncio
@pytest.mark.parametrize("day_index", [None, 1, 3])
async def test_zero_weights_keep_existing_pairings_and_day_rotation(day_index):
    context = make_context(("top", "bottom", "shoes", "outerwear"))
    context["weather"].apparent_temp_c = 9
    context["profile"].explicit.liked_styles = ["commute"]
    for garment in context["garments"]:
        if garment.garment_id.endswith("_2"):
            garment.tags.style_tags = ["commute"]
    context["day_index"] = day_index
    stylist = RuleBasedStylist()
    original = await stylist.propose(context)

    context["profile"].learned_weights = {"commute": 0.0, "white": 0.0}
    unchanged = await stylist.propose(context)

    assert unchanged == original
    if day_index is None:
        assert [outfit.garment_ids for outfit in unchanged.outfits] == [
            ["top_2", "bottom_0", "outerwear_0"],
            ["top_1", "bottom_2", "outerwear_0"],
        ]
    else:
        assert unchanged.outfits[0].garment_ids == [
            ("top_2", "top_0", "top_1")[day_index % 3],
            f"bottom_{day_index % 3}",
            f"shoes_{day_index % 3}",
            "outerwear_0",
        ]


@pytest.mark.asyncio
async def test_learned_order_applies_to_categories_without_changing_selection_rules():
    context = make_context(("top", "bottom", "shoes", "outerwear"))
    context["weather"].apparent_temp_c = 9
    context["profile"].learned_weights = {"minimal": 1.0}
    for garment in context["garments"]:
        if garment.garment_id.endswith("_1"):
            garment.tags.style_tags = ["minimal"]
    stylist = RuleBasedStylist()

    ordinary = await stylist.propose(context)
    assert [outfit.garment_ids for outfit in ordinary.outfits] == [
        ["top_1", "bottom_1", "outerwear_1"],
        ["top_2", "bottom_2", "outerwear_1"],
    ]
    for day_index, selected in enumerate((1, 0, 2, 1)):
        context["day_index"] = day_index
        planned = await stylist.propose(context)
        assert planned.outfits[0].garment_ids == [
            f"top_{selected}", f"bottom_{selected}", f"shoes_{selected}", "outerwear_1",
        ]

    dress_context = make_context(("dress",))
    dress_context["garments"][1].tags.style_tags = ["minimal"]
    dress_context["profile"].learned_weights = {"minimal": 1.0}
    assert (await stylist.propose(dress_context)).outfits[0].garment_ids == ["dress_1"]


@pytest.mark.asyncio
async def test_repeated_attribute_key_is_only_scored_once():
    context = make_context()
    tags = context["garments"][0].tags
    tags.style_tags = ["minimal"]
    tags.color = tags.pattern = tags.fit = "minimal"
    context["garments"][1].tags.style_tags = ["minimal", "clean"]
    context["profile"].learned_weights = {"minimal": 1.0, "clean": 1.0}

    draft = await RuleBasedStylist().propose(context)

    assert draft.outfits[0].garment_ids[0] == "top_1"


@pytest.mark.parametrize("action", ["like", "dislike"])
def test_feedback_memory_changes_next_rule_recommendation_and_avoids_stay_filtered(action):
    with support.app_client(review_backend="sql") as (client, _app):
        ids = []
        for category, style in (("top", "casual"), ("top", "minimal"), ("bottom", None)):
            image_id = support.upload_id(client)
            ids.append(support.add_garment(
                client, image_id, category=category, style_tags=[style] if style else [],
            ))
        payload = {"city": "上海", "date": "2026-12-13", "scene": "casual"}

        def recommend(key):
            reply = support.submit(client, "/api/v1/recommendations", payload, key=key)
            job = support.wait_job(client, reply.json()["data"]["job_id"])
            assert job["status"] == "succeeded", job
            return job["result"]["outfits"]

        original = recommend("memory-before")
        assert original[0]["garment_ids"][0] == ids[0]
        target = original[1] if action == "like" else original[0]
        feedback = support.submit(client, "/api/v1/feedback", {
            "outfit_id": target["outfit_id"], "action": action,
        }, key="memory-feedback")
        assert feedback.status_code == 201
        memory = support.wait_job(client, feedback.json()["data"]["memory_job_id"])
        assert memory["status"] == "succeeded", memory

        updated = recommend("memory-after")
        assert updated[0]["garment_ids"][0] == ids[1]
        saved = client.put("/api/v1/preferences", headers=support.headers(), json={
            "liked_styles": [], "avoid_tags": ["minimal"],
        })
        assert saved.status_code == 200
        filtered = recommend("memory-avoid")
        assert all(ids[1] not in outfit["garment_ids"] for outfit in filtered)
