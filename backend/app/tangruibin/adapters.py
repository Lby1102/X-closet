"""Integration seams and local demo implementations for teammate-owned services."""
from __future__ import annotations

from datetime import date, datetime, timezone
import os
from typing import Protocol

from app.tangruibin.schemas import Candidate, Garment, Preferences, Profile, RecommendationDraft, ReviewResult, Scene, Tags, Trend, Weather


class WeatherPort(Protocol):
    async def get(self, city: str, day: date) -> Weather: ...


class WardrobePort(Protocol):
    async def list_confirmed(self, user_id: str) -> list[Garment]: ...
    async def search(self, user_id: str, image_id: str, limit: int = 10) -> list[Candidate]: ...
    async def search_with_warnings(
        self, user_id: str, image_id: str, limit: int = 10
    ) -> tuple[list[Candidate], list[str]]: ...


class ProfilePort(Protocol):
    async def get(self, user_id: str) -> Profile: ...


class TrendPort(Protocol):
    async def search(self, scene: str, season: str, limit: int = 3,
                     user_id: str | None = None) -> list[Trend]: ...

    async def search_with_warnings(self, scene: str, season: str, limit: int = 3,
                                   *, user_id: str) -> tuple[list[Trend], list[str]]: ...


class StylistPort(Protocol):
    async def propose(self, context: dict, previous_issues: list[dict] | None = None) -> RecommendationDraft: ...


class ReviewPort(Protocol):
    async def check(self, user_id: str, draft: RecommendationDraft, weather: Weather,
                    profile: Profile) -> ReviewResult: ...


class DemoWeather:
    async def get(self, city: str, day: date) -> Weather:
        fixture = os.getenv("XCLOSET_WEATHER_FIXTURES", "off").strip().lower()
        if fixture == "off":
            return Weather(apparent_temp_c=26, rain_probability=0, wind_kph=5,
                           fetched_at=datetime.now(timezone.utc))
        if fixture == "hot":
            return Weather(apparent_temp_c=32, rain_probability=0, wind_kph=4,
                           fetched_at=datetime.now(timezone.utc))
        if fixture == "rain":
            return Weather(apparent_temp_c=9, rain_probability=85, wind_kph=22,
                           fetched_at=datetime.now(timezone.utc))
        if fixture == "fail":
            raise RuntimeError("固定天气夹具模拟天气服务故障")
        return Weather(apparent_temp_c=18, rain_probability=15, wind_kph=8,
                       fetched_at=datetime.now(timezone.utc))


class DemoWardrobe:
    def __init__(self):
        self.items = [
            Garment(garment_id="g_top_white", image_id="img_top_white", image_url="/demo/white-shirt.jpg",
                    tags=Tags(category="top", color="白色", warmth="light", style_tags=["简约", "通勤"])),
            Garment(garment_id="g_top_blue", image_id="img_top_blue", image_url="/demo/blue-knit.jpg",
                    tags=Tags(category="top", color="蓝色", warmth="medium", style_tags=["休闲", "复古"])),
            Garment(garment_id="g_bottom_black", image_id="img_bottom_black", image_url="/demo/black-trousers.jpg",
                    tags=Tags(category="bottom", color="黑色", warmth="medium", style_tags=["简约", "通勤"])),
            Garment(garment_id="g_bottom_jeans", image_id="img_bottom_jeans", image_url="/demo/jeans.jpg",
                    tags=Tags(category="bottom", color="蓝色", warmth="medium", style_tags=["休闲"])),
            Garment(garment_id="g_outer_beige", image_id="img_outer_beige", image_url="/demo/beige-coat.jpg",
                    tags=Tags(category="outerwear", color="米色", warmth="warm", style_tags=["优雅", "通勤"])),
            Garment(garment_id="g_shoes_white", image_id="img_shoes_white", image_url="/demo/sneakers.jpg",
                    tags=Tags(category="shoes", color="白色", warmth="light", style_tags=["休闲"])),
        ]
        self.fixture_items = [
            Garment(garment_id="g_fx_top", image_id="img_fx_top", image_url="/media/fixture/img_fx_top.jpg",
                    tags=Tags(category="top", color="blue", pattern="solid", fit="regular", warmth="light", style_tags=["minimal"])),
            Garment(garment_id="g_fx_bottom", image_id="img_fx_bottom", image_url="/media/fixture/img_fx_bottom.jpg",
                    tags=Tags(category="bottom", color="navy", pattern="solid", fit="regular", warmth="light", style_tags=["minimal"])),
            Garment(garment_id="g_fx_shoes", image_id="img_fx_shoes", image_url="/media/fixture/img_fx_shoes.jpg",
                    tags=Tags(category="shoes", color="black", pattern="solid", fit="regular", warmth="light", style_tags=["minimal"])),
        ]

    async def list_confirmed(self, user_id: str) -> list[Garment]:
        return list(self.fixture_items if user_id == "u_fx_review" else self.items)

    async def search(self, user_id: str, image_id: str, limit: int = 10) -> list[Candidate]:
        items = self.fixture_items if user_id == "u_fx_review" else self.items
        return [Candidate(garment_id=g.garment_id, image_url=g.image_url, score=0.9 - i * 0.05)
                for i, g in enumerate(items[:limit])]

    async def search_with_warnings(
        self, user_id: str, image_id: str, limit: int = 10
    ) -> tuple[list[Candidate], list[str]]:
        return await self.search(user_id, image_id, limit), []


class DemoProfile:
    async def get(self, user_id: str) -> Profile:
        if user_id == "u_fx_review":
            return Profile(explicit=Preferences(liked_styles=["minimal"], avoid_tags=["plaid"]),
                           learned_weights={}, inspiration_image_urls=[], version=1)
        return Profile(explicit=Preferences(liked_styles=["简约", "通勤"], avoid_tags=[]),
                       learned_weights={"简约": 0.2}, inspiration_image_urls=[], version=1)


class DemoTrends:
    async def search(self, scene: str, season: str, limit: int = 3,
                     user_id: str | None = None) -> list[Trend]:
        return [Trend(summary=f"{season} {scene}：简洁的中性色搭配", tags=["简约", "中性色"],
                      source_url="https://example.invalid/demo-trend")][:limit]

    async def search_with_warnings(self, scene: str, season: str, limit: int = 3,
                                   *, user_id: str) -> tuple[list[Trend], list[str]]:
        """Normalize trend results and warnings for the recommendation workflow."""
        try:
            items = await self.search(scene, season, limit=limit, user_id=user_id)
            return items, []
        except Exception:
            return [], ["TREND_UNAVAILABLE：趋势查询失败，本次使用衣橱和用户偏好继续推荐。"]


class RuleBasedStylist:
    """Local deterministic fallback; replace with the team's multimodal model adapter."""
    async def propose(self, context: dict, previous_issues: list[dict] | None = None) -> RecommendationDraft:
        items: list[Garment] = context["garments"]
        excluded = {issue.get("garment_id") for issue in (previous_issues or [])}
        grouped: dict[str, list[Garment]] = {}
        for item in items:
            if item.garment_id not in excluded:
                grouped.setdefault(item.tags.category, []).append(item)

        profile = context["profile"]
        liked = set(profile.explicit.liked_styles)
        learned = getattr(profile, "learned_weights", {}) or {}

        def preference_rank(garment: Garment) -> tuple[int, float]:
            tags = garment.tags
            explicit_score = sum(tag in liked for tag in tags.style_tags)
            # Memory stores plain, lowercase tag keys. Match each attribute once.
            attributes = {
                str(value).strip().lower()
                for value in (
                    *tags.style_tags,
                    getattr(tags, "color", None),
                    getattr(tags, "pattern", None),
                    getattr(tags, "fit", None),
                )
                if value
            }
            learned_score = sum(learned.get(value, 0.0) for value in attributes)
            return explicit_score, learned_score

        has_learned_preferences = any(learned.values())
        for category, garments in grouped.items():
            # Keep the previous top-only preference ordering until feedback exists.
            if category == "top" or has_learned_preferences:
                garments.sort(key=preference_rank, reverse=True)

        tops = grouped.get("top", [])
        bottoms = grouped.get("bottom", [])
        if not tops or not bottoms:
            # A one-piece dress may form a complete outfit by itself.
            dresses = grouped.get("dress", [])
            if dresses:
                return RecommendationDraft(outfits=[{"garment_ids": [dresses[0].garment_id],
                    "reason": "以衣橱中的连衣裙作为完整搭配，兼顾当前场景与天气。"}])
            return RecommendationDraft(outfits=[])
        ranked = tops
        index = context.get("day_index", None)
        if index is not None:
            # Planning mode: rotate for variety across days
            pairings = [(ranked[index % len(ranked)], bottoms[index % len(bottoms)])]
        else:
            # Normal recommendation mode: pick best and alternative
            pairings = [(ranked[0], bottoms[0]), (ranked[-1], bottoms[-1])]
        output = []
        for top, bottom in pairings:
            ids = [top.garment_id, bottom.garment_id]
            # Add shoes only in planning mode (day_index present) to match RuleStylist
            if context.get("day_index") is not None:
                shoes_list = grouped.get("shoes", [])
                if shoes_list:
                    shoes = shoes_list[context["day_index"] % len(shoes_list)]
                    ids.append(shoes.garment_id)
            coat = next(iter(grouped.get("outerwear", [])), None)
            added_coat = False
            if coat and context["weather"].apparent_temp_c < 14:
                ids.append(coat.garment_id)
                added_coat = True
            if len(output) and ids == output[0]["garment_ids"]:
                continue
            style = "、".join(top.tags.style_tags[:2] + bottom.tags.style_tags[:1]) or "协调"
            outfit_desc = f"{style}风格组合"
            if added_coat:
                outfit_desc += "、外套"
            output.append({"garment_ids": ids, "reason": f"{outfit_desc}；结合{context['weather'].apparent_temp_c:g}℃天气选择衣物。"})
        return RecommendationDraft(outfits=output[:2])


class FixedReviewStylist:
    """Deterministic fixture generator for the three review acceptance paths."""

    def __init__(self, fallback):
        self.fallback = fallback

    async def propose(self, context: dict, previous_issues: list[dict] | None = None) -> RecommendationDraft:
        request = context.get("request")
        marker = (request.request or "").strip().upper() if request else ""
        if not marker.startswith("FIXTURE:"):
            return await self.fallback.propose(context, previous_issues)
        by_category: dict[str, str] = {}
        for garment in context.get("garments", []):
            by_category.setdefault(garment.tags.category, garment.garment_id)
        try:
            valid_ids = [by_category[category] for category in ("top", "bottom", "shoes")]
        except KeyError as exc:
            raise ValueError("固定复核样例需要已确认的 top、bottom、shoes 单品") from exc
        case = marker.split(":", 1)[1]
        if case == "PASS":
            return RecommendationDraft(outfits=[{"garment_ids": valid_ids,
                                                  "reason": "轻薄的纯色搭配，适合温暖无雨的通勤日。"}])
        if case == "REVISE":
            ids = [*valid_ids[:2], "g_fx_missing"] if not previous_issues else valid_ids
        elif case == "FAIL":
            ids = [*valid_ids[:2], "g_fx_missing"] if not previous_issues else [*valid_ids[:2], "g_fx_still_missing"]
        else:
            raise ValueError("固定样例 request 仅支持 FIXTURE:PASS、FIXTURE:REVISE、FIXTURE:FAIL")
        return RecommendationDraft(outfits=[{"garment_ids": ids,
                                              "reason": "轻薄的纯色搭配，适合温暖无雨的通勤日。"}])


class LocalReview:
    """Demo checker using the same four-argument contract as the review module."""
    def __init__(self, wardrobe: WardrobePort):
        self.wardrobe = wardrobe
        self.calls = 0

    async def check(self, user_id: str, draft: RecommendationDraft, weather: Weather,
                    profile: Profile) -> ReviewResult:
        self.calls += 1
        confirmed = await self.wardrobe.list_confirmed(user_id)
        confirmed_ids = {garment.garment_id for garment in confirmed}
        issues = []
        for outfit in draft.outfits:
            for garment_id in outfit.garment_ids:
                if garment_id not in confirmed_ids:
                    issues.append({"garment_id": garment_id, "reason": "当前用户的已确认衣橱中没有这件单品，请从该衣橱选择替代单品。"})
        return ReviewResult(passed=not issues, issues=issues)


class WardrobeServiceAdapter:
    """Translate the team's wardrobe.list / closet.search APIs to recommendation ports."""

    def __init__(self, wardrobe, closet):
        self.wardrobe = wardrobe
        self.closet = closet

    async def list_confirmed(self, user_id: str) -> list[Garment]:
        items = await self.wardrobe.list(user_id)
        return [Garment.model_validate(item.model_dump()) for item in items]

    async def search(self, user_id: str, image_id: str, limit: int = 10) -> list[Candidate]:
        items = await self.closet.search(user_id, image_id, limit=limit)
        return [Candidate.model_validate(item.model_dump()) for item in items]

    async def search_with_warnings(
        self, user_id: str, image_id: str, limit: int = 10
    ) -> tuple[list[Candidate], list[str]]:
        """Preserve partial-search warnings from the shared closet service."""
        search_with_warnings = getattr(self.closet, "search_with_warnings", None)
        if not callable(search_with_warnings):
            return await self.search(user_id, image_id, limit), []

        items, warnings = await search_with_warnings(user_id, image_id, limit=limit)
        candidates = [Candidate.model_validate(item.model_dump()) for item in items]
        return candidates, list(warnings or [])


class MemoryProfileAdapter:
    """Translate memory.get(user_id) to the recommendation Profile port."""

    def __init__(self, memory):
        self.memory = memory

    async def get(self, user_id: str) -> Profile:
        profile = await self.memory.get(user_id)
        return Profile.model_validate(profile.model_dump())


class TrendsServiceAdapter:
    """Normalize the team's trends search result and warning tuple."""

    def __init__(self, trends):
        self.trends = trends

    async def search(self, scene: str, season: str, limit: int = 3,
                     user_id: str | None = None) -> list[Trend]:
        items = await self.trends.search(scene, season, limit=limit, user_id=user_id)
        return [Trend.model_validate(item.model_dump()) for item in items]

    async def search_with_warnings(self, scene: str, season: str, limit: int = 3,
                                   *, user_id: str) -> tuple[list[Trend], list[str]]:
        items, warnings = await self.trends.search_with_warnings(
            scene, season, limit=limit, user_id=user_id
        )
        return [Trend.model_validate(item.model_dump()) for item in items], list(warnings)


def season_for(day: date) -> str:
    return {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
            6: "summer", 7: "summer", 8: "summer", 9: "autumn", 10: "autumn", 11: "autumn"}[day.month]
