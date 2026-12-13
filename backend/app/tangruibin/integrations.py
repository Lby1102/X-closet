"""Composition helpers for connecting recommendation ports to shared services."""
from __future__ import annotations

from typing import Any

from app.guozijun.planning import filter_candidates_for_weather
from app.shared.models import RecommendationCreateRequest, RecommendationDraft, Scene
from app.tangruibin.adapters import (
    MemoryProfileAdapter,
    TrendsServiceAdapter,
    WardrobeServiceAdapter,
    season_for,
)
from app.tangruibin.context import compress
from app.tangruibin.services import RecommendationService


class PlanningRecommendationStylist:
    """Adapt the recommendation stylist to the planner's single-day port.

    Planning keeps its own per-day review and persistence steps, but uses the same
    injected stylist, user profile, and trend source as a normal recommendation.
    Candidate and packing limits are enforced before and after generation.
    """

    def __init__(self, recommendation: RecommendationService) -> None:
        self.recommendation = recommendation

    async def propose(
        self,
        *,
        user_id: str,
        day: Any,
        weather: Any,
        candidates: list[Any],
        avoid_tags: list[str],
        allowed: set[str] | None = None,
        previous_issues: list[str] | None = None,
    ) -> tuple[list[str], str]:
        day_date = day.date
        scene = str(getattr(day.scene, "value", day.scene))
        allowed_ids = None if allowed is None else set(allowed)
        blocked = [str(tag).casefold() for tag in avoid_tags if str(tag).strip()]

        eligible = []
        for garment in candidates:
            if allowed_ids is not None and garment.garment_id not in allowed_ids:
                continue
            garment_text = " ".join(
                str(value)
                for value in (
                    garment.tags.category,
                    garment.tags.color,
                    garment.tags.pattern,
                    garment.tags.fit,
                    *(garment.tags.style_tags or []),
                )
                if value
            ).casefold()
            if any(tag in garment_text for tag in blocked):
                continue
            eligible.append(garment)

        # Match the planner's own warmth/rain filtering before the shared stylist
        # sees candidates. Otherwise it can choose a light garment that the planner's
        # reviewer will correctly reject (e.g. a light top on a cold rainy day).
        eligible = filter_candidates_for_weather(eligible, weather)
        if not eligible:
            return [], ""

        profile = await self.recommendation.profile.get(user_id)
        trends = []
        if self.recommendation.trends is not None:
            try:
                trends, _warnings = await self.recommendation.trends.search_with_warnings(
                    scene,
                    season_for(day_date),
                    limit=3,
                    user_id=user_id,
                )
            except Exception:
                # Trends are best-effort for the recommendation workflow too.
                trends = []

        request = RecommendationCreateRequest(
            city=getattr(weather, "city", None) or "多日规划",
            date=day_date,
            scene=Scene(scene),
        )
        context = {
            "user_id": user_id,
            "request": request,
            "weather": weather,
            "garments": eligible,
            "profile": profile,
            "trends": trends,
            "compressed": compress([], fallback_scene=scene),
            "reference_image_id": None,
            "inspiration_image_urls": list(profile.inspiration_image_urls[:3]),
            "allowed_garment_ids": sorted(allowed_ids) if allowed_ids is not None else None,
            "avoid_tags": list(avoid_tags),
            "day_index": int(getattr(day, "index", 0)),
        }
        review_issues = []
        for issue in previous_issues or []:
            garment_id, separator, reason = issue.partition(": ")
            review_issues.append({
                "garment_id": garment_id if separator else "",
                "reason": reason if separator else issue,
            })
        draft = await self.recommendation.stylist.propose(context, review_issues or None)
        if not isinstance(draft, RecommendationDraft):
            draft = RecommendationDraft.model_validate(draft)
        if not draft.outfits:
            return [], ""

        outfit = draft.outfits[0]
        eligible_ids = {garment.garment_id for garment in eligible}
        if any(garment_id not in eligible_ids for garment_id in outfit.garment_ids):
            return [], ""
        return list(outfit.garment_ids), outfit.reason


def build_recommendation_service(*, weather, wardrobe, closet, memory, trends,
                                 stylist=None, review=None) -> RecommendationService:
    """Build the recommendation workflow around the shared service interfaces.

    Expected shared interfaces:
    - wardrobe.list(user_id)
    - closet.search(user_id, image_id, limit=10)
    - memory.get(user_id)
    - trends.search_with_warnings(scene, season, limit=3, user_id=...)

    This module contains only interface adapters; shared service implementations are
    provided by the caller and are not copied into this project.
    """
    return RecommendationService(
        weather=weather,
        wardrobe=WardrobeServiceAdapter(wardrobe, closet),
        profile=MemoryProfileAdapter(memory),
        trends=TrendsServiceAdapter(trends),
        stylist=stylist,
        review=review,
    )
