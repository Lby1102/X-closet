from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

from app.schemas import RecommendationRequest
from app.services import RecommendationService


@dataclass
class JobContext:
    """Stable handler contract for the shared Job framework."""

    user_id: str
    params: Mapping[str, Any]
    job_id: str
    job_type: str
    set_stage_fn: Callable[[str, str], None]
    warnings: list[str] = field(default_factory=list)

    def param(self, name: str, default: Any = None) -> Any:
        return self.params.get(name, default)

    def set_stage(self, stage: str) -> None:
        self.set_stage_fn(self.job_id, stage)

    def add_warning(self, message: str) -> None:
        if message and message.strip():
            self.warnings.append(message.strip())

Handler = Callable[[JobContext], Awaitable[Mapping[str, Any]]]


def recommendation_processor(service: RecommendationService) -> Handler:
    """Create the callable registered for Job type ``recommendation``."""

    async def handle(ctx: JobContext) -> Mapping[str, Any]:
        ctx.set_stage("loading_context")
        payload = RecommendationRequest.model_validate(ctx.params)
        ctx.set_stage("generating_and_reviewing")
        recommendation = await service.generate(ctx.user_id, payload)
        saved = recommendation.model_dump(mode="json")
        return saved

    handle.service = service
    return handle


def plan_processor(service) -> Handler:
    from app.planning import PlanningService
    from app.schemas import PlanRequest

    planning = PlanningService(service)

    async def handle(ctx: JobContext) -> Mapping[str, Any]:
        ctx.set_stage("querying_daily_weather")
        request = PlanRequest.model_validate(ctx.params)
        plan = await planning.build(ctx.user_id, request)
        for warning in plan.pop("warnings", []):
            ctx.add_warning(warning)
        ctx.set_stage("saving_plan")
        return plan

    handle.service = service
    return handle
