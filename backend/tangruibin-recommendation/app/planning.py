from __future__ import annotations

import asyncio
from itertools import product
from uuid import uuid4

from app.schemas import PlanRequest, RecommendationRequest
from app.services import RecommendationService, WorkflowError


class PlanningService:
    """Daily recommendation orchestration, one accepted outfit per date."""

    def __init__(self, recommendation: RecommendationService):
        self.recommendation = recommendation

    async def build(self, user_id: str, request: PlanRequest) -> dict:
        weather_results = await asyncio.gather(*[
            self.recommendation.weather.get(request.city, day.date) for day in request.days
        ], return_exceptions=True)
        if any(isinstance(item, Exception) for item in weather_results):
            raise WorkflowError("WEATHER_UNAVAILABLE", "多日规划有日期无法获取天气。", True)

        options = []
        warnings: list[str] = []
        for day, weather in zip(request.days, weather_results):
            result = await self.recommendation.generate(
                user_id,
                RecommendationRequest(city=request.city, date=day.date, scene=day.scene),
                weather_override=weather,
            )
            options.append(result.outfits)
            warnings.extend(result.warnings)

        best = None
        best_ids: list[str] = []
        for combination in product(*options):
            ids = list(dict.fromkeys(gid for outfit in combination for gid in outfit.garment_ids))
            if best is None or len(ids) < len(best_ids):
                best, best_ids = combination, ids
            if len(ids) <= request.max_items:
                best, best_ids = combination, ids
                break
        if best is None or len(best_ids) > request.max_items:
            raise WorkflowError("PLAN_CONSTRAINT_UNSATISFIED", "在允许的一次调整后仍无法满足打包件数上限。")

        plan_id = f"plan_{uuid4().hex[:12]}"
        days = [
            {"date": input_day.date.isoformat(), "outfit": outfit.model_dump(mode="json")}
            for input_day, outfit in zip(request.days, best)
        ]
        return {
            "plan_id": plan_id,
            "days": days,
            "packing_garment_ids": best_ids,
            "warnings": list(dict.fromkeys(warnings)),
        }
