"""推荐编排（唐睿彬）在统一后端里的装配入口。

原来的 ``tangruibin-recommendation/app`` 是第二个 FastAPI 应用 + 第二套 ``app`` 包；
收敛后业务代码原样搬到这里，外壳由骨架提供：

    app/main.py:create_app
        -> app/guozijun/bootstrap.py:build_services
            -> app/tangruibin.register(services)      # 本文件
                -> build_recommendation_service(...)  # 依赖注入：天气/衣橱/画像/趋势/复核
                -> services.jobs.register("recommendation", handler)

推荐读到的衣橱、画像、复核都来自 ``Services``（同一套 SQL 数据源），不再有
``DemoWardrobe`` 之类的进程内副本。:

    services.wardrobe     刘博远的 WardrobeService（底层 SqlGarmentRepository）
    services.closet       刘博远的 ClosetSearchService
    services.memory       刘博远的 MemoryService（画像/偏好）
    services.trends       刘博远的 TrendsService
    services.review       复核端口（默认 SqlWardrobeReview，徐宇飞可直接替换）
"""

from __future__ import annotations

import logging
from typing import Any

from app.db import repositories as repo
from app.shared.models import JobType, RecommendationCreateRequest

__all__ = ["build_service", "register"]

logger = logging.getLogger(__name__)


def build_service(services: Any, *, stylist: Any = None, review: Any = None) -> Any:
    """按骨架的服务实例装配推荐编排（缺衣橱时返回 None）。"""
    from app.tangruibin.integrations import build_recommendation_service

    if getattr(services, "wardrobe", None) is None:
        return None

    return build_recommendation_service(
        weather=services.weather,
        wardrobe=services.wardrobe,
        closet=getattr(services, "closet", None),
        memory=getattr(services, "memory", None),
        trends=getattr(services, "trends", None),
        stylist=stylist,
        review=review if review is not None else getattr(services, "review", None),
    )


def register(services: Any, *, stylist: Any = None) -> Any:
    """装配推荐服务并注册 ``recommendation`` 任务处理函数。"""
    service = build_service(services, stylist=stylist)
    if service is None:
        logger.info("未装配推荐服务：衣橱服务不可用，recommendation 继续使用占位实现")
        return None

    services.recommendation = service

    async def handler(ctx: Any) -> dict[str, Any]:
        request = RecommendationCreateRequest.model_validate(dict(ctx.params))
        ctx.set_stage("loading_context")
        # 获取一次并将同一对象传入生成/复核，落库也存这一份实际使用的快照。
        weather = await services.weather.get(request.city, request.date)
        result = await service.generate(ctx.user_id, request, weather_override=weather)
        ctx.set_stage("saving_recommendation")
        for warning in result.warnings:
            ctx.add_warning(warning)

        # 与 Job.succeeded/result 同一 SQLAlchemy Session/事务提交。
        def persist(session: Any) -> dict[str, Any]:
            saved = repo.save_recommendation_in_session(
                session,
                ctx.user_id,
                [(outfit.garment_ids, outfit.reason) for outfit in result.outfits],
                warnings=list(result.warnings),
                weather_snapshot=weather.model_dump(mode="json"),
            )
            return saved.model_dump(mode="json")

        ctx.defer_success(persist)
        return {}

    services.jobs.register(JobType.recommendation, handler)
    logger.info("已装配唐睿彬的推荐编排（recommendation handler）")
    return service
