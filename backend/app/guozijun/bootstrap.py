"""服务装配：一个对象持有全部服务，``create_app()`` 与 Worker 共用。

这是全组唯一的**装配入口**（其它模块不要自己再建 FastAPI app）：

    app/main.py:create_app()
        -> build_services(settings)                    # 本文件
            -> JobService + 我的四块（images / jobs / weather / planning）
            -> app/api/legacy_bridge.build_module()     # 刘博远：识别/衣橱/趋势/记忆
                （注入 SQL 端口：garments / profiles / feedbacks / inspirations）
            -> app/integration/review.SqlWardrobeReview # 复核端口（默认，可替换）
            -> app/tangruibin.register()               # 唐睿彬：推荐编排
        -> 17 个端点（app/api/contract_routes.py + app/guozijun/router.py）

数据源只有一份：
    * 衣橱 = ``garments`` 表，读写都经 ``app.db.repositories``；
    * 推荐、复核、多日规划都通过 ``services.wardrobe``（刘博远的 ``WardrobeService``）
      读同一张表，不存在第二份内存衣橱；
    * 偏好 = ``profiles.explicit``，反馈 = ``feedbacks``，画像 = ``profiles``。

换实现只改这里：
    build_services(settings, review=徐宇飞的检查器, stylist=唐睿彬的生成器)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings, get_settings
from app.core.db import Database
from app.guozijun.images import ImageService, build_image_service
from app.guozijun.jobs import JobContext, JobService
from app.guozijun.planning import PlanningService
from app.guozijun.weather import WeatherService
from app.shared.models import JobType

__all__ = ["Services", "build_services"]

logger = logging.getLogger(__name__)


@dataclass
class Services:
    """一次装配的全部服务。"""

    settings: Settings
    db: Database
    images: ImageService
    jobs: JobService
    weather: WeatherService
    planning: PlanningService
    #: ``app.guozijun.worker.WorkerLoop``（惰性导入，避免 ``python -m ...worker`` 重复加载）
    worker: Any = None
    #: job_type -> 实现来源（"liuboyuan" / "tangruibin" / "mock" / "guozijun"）
    handlers: dict[str, str] = field(default_factory=dict)

    # ---- 业务模块服务（装配完成后可读；不可用时为 None） ------------------ #
    #: 刘博远 WardrobeService（底层 SqlGarmentRepository，读 garments 表）
    wardrobe: Any = None
    #: 刘博远 ClosetSearchService（以图搜衣）
    closet: Any = None
    #: 刘博远 GarmentRecognitionService（识别）
    recognition: Any = None
    #: 刘博远 MemoryService（画像/偏好，读写 profiles / feedbacks）
    memory: Any = None
    #: 刘博远 TrendsService（趋势）
    trends: Any = None
    #: 唐睿彬 RecommendationService（推荐编排）
    recommendation: Any = None
    #: 复核端口：默认 SqlWardrobeReview，可换徐宇飞的 review.check
    review: Any = None

    def close(self) -> None:
        self.db.dispose()


def build_services(
    settings: Settings | None = None,
    *,
    start_worker: bool = False,
    review: Any = None,
    stylist: Any = None,
) -> Services:
    """装配框架 + 各模块，并注册全部任务处理函数。"""
    conf = settings or get_settings()
    db = Database(conf.resolved_database_url, echo=conf.sql_echo)
    if conf.uses_sqlite:
        # 开发/演示：SQLite 直接建表；生产用 alembic upgrade head
        db.create_all()

    images = build_image_service(db, conf)
    weather = WeatherService(conf)
    planning = PlanningService(db, conf, weather)
    jobs = JobService(db, conf)

    services = Services(
        settings=conf,
        db=db,
        images=images,
        jobs=jobs,
        weather=weather,
        planning=planning,
    )
    # 1) 骨架自己的实现（多日规划）
    _register_own_handlers(services)
    # 2) 各模块装配：真实 handler + 服务实例
    _assemble_modules(services, review=review, stylist=stylist)
    # 3) 仍没有实现的端点才装契约占位（避免「先占位再覆盖」的重复注册告警）
    _register_mock_handlers(services)

    if services.settings.tryon_provider != "mock":
        from app.integration.model_gateway import ModelGateway
        from app.tryon.quality import QualityInspector
        from app.tryon.service import build_handler
        if services.settings.tryon_provider == "relay":
            from app.tryon.relay_provider import RelayEditProvider
            provider = RelayEditProvider(services.settings)
        else:
            from app.tryon.provider import FashnProvider
            provider = FashnProvider(services.settings)
        services.jobs.register("tryon", build_handler(
            services, provider, QualityInspector(ModelGateway.from_settings(services.settings, "vision"))
        ))
        services.handlers["tryon"] = services.settings.tryon_provider

    if start_worker and conf.job_backend == "polling":
        # 惰性导入：worker 模块会 import 本文件，顶层导入会让 `python -m app.guozijun.worker`
        # 触发 runpy 的重复加载警告
        from app.guozijun.worker import WorkerLoop

        services.worker = WorkerLoop(services, conf)
    return services


# --------------------------------------------------------------------------- #
# 各模块装配
# --------------------------------------------------------------------------- #
def _assemble_modules(
    services: Services, *, review: Any = None, stylist: Any = None
) -> None:
    """把刘博远 / 徐宇飞（复核）/ 唐睿彬的模块接到骨架。"""
    module = None
    try:
        from app.api.legacy_bridge import build_handlers, build_module

        module = build_module(services)
    except Exception as exc:  # pragma: no cover - 模块缺失/接口漂移
        logger.info("刘博远模块桥接跳过：%s", exc)
        module = None

    if module is not None:
        services.wardrobe = module.wardrobe
        services.closet = module.closet
        services.recognition = module.recognition
        services.memory = module.memory
        services.trends = module.trends

        try:
            handlers = build_handlers(services, module)
        except Exception as exc:  # pragma: no cover
            logger.warning("刘博远任务处理函数装配失败：%s", exc)
            handlers = {}
        for job_type, handler in handlers.items():
            services.jobs.register(job_type, handler)
            services.handlers[job_type] = "liuboyuan"

        services.review = _resolve_review(services, module.wardrobe, review)
        if services.settings.visual_review_enabled:
            from app.integration.model_review import build_model_visual_review
            services.review = build_model_visual_review(
                services.settings, rule_review=services.review, images=services.images
            )
    elif review is not None:
        services.review = review

    # 推荐编排：依赖上面的 wardrobe / memory / trends / review
    if services.wardrobe is None:
        logger.info("衣橱服务不可用，推荐编排继续使用契约占位实现")
        return
    if stylist is None and services.settings.recommendation_backend == "model":
        from app.tangruibin.model_stylist import build_model_stylist
        stylist = build_model_stylist(services.settings, images=services.images)
    if stylist is None and services.settings.review_scenario_stylist:
        from app.tangruibin.adapters import FixedReviewStylist, RuleBasedStylist

        stylist = FixedReviewStylist(RuleBasedStylist())
        logger.warning("固定复核验收 stylist 已启用；仅用于显式验收配置")
    try:
        from app.tangruibin import register as register_recommendation

        recommendation_service = register_recommendation(services, stylist=stylist)
        if recommendation_service is not None:
            if services.settings.context_backend == "model":
                from app.tangruibin.context import build_model_context_compressor
                recommendation_service.compressor = build_model_context_compressor(services.settings)
            services.handlers["recommendation"] = "tangruibin"
            from app.guozijun.ports import ReviewPortAdapter
            from app.tangruibin.integrations import PlanningRecommendationStylist

            services.planning.stylist = PlanningRecommendationStylist(recommendation_service)
            services.planning.reviewer = ReviewPortAdapter(
                recommendation_service.review.check,
                profile_provider=recommendation_service.profile.get,
            )
            logger.info("多日规划已接入唐睿彬的 stylist 与共享复核端口")
    except Exception as exc:  # pragma: no cover - 推荐模块缺失/接口漂移
        logger.warning("推荐模块装配失败，继续使用占位实现：%s", exc)


# --------------------------------------------------------------------------- #
# 复核端口选择
# --------------------------------------------------------------------------- #
def _resolve_review(services: Services, wardrobe: Any, override: Any = None) -> Any:
    """按 ``XCLOSET_REVIEW_BACKEND`` 选复核实现。

    * ``auto``（默认）：有 ``backend/xuyufei-review`` 就用徐宇飞的真实复核，否则用内置 SQL 版；
    * ``external``：强制用徐宇飞的 ``review.check``，缺失时直接报错（联调时用）；
    * ``sql``：强制用内置 :class:`~app.integration.review.SqlWardrobeReview`。
    """
    if override is not None:
        return override

    mode = (services.settings.review_backend or "auto").strip().lower()
    if mode in {"auto", "external"}:
        try:
            from app.integration.xuyufei_review import ExternalReview, is_available

            if is_available():
                reviewer = ExternalReview(wardrobe)
                logger.info("复核端口：徐宇飞的 review.check（PR #4）")
                return reviewer
            if mode == "external":
                raise RuntimeError(
                    "XCLOSET_REVIEW_BACKEND=external，但未找到 backend/xuyufei-review"
                )
        except Exception as exc:
            if mode == "external":
                raise
            logger.info("徐宇飞复核器不可用，改用内置 SQL 版：%s", exc)

    from app.integration.review import SqlWardrobeReview

    logger.info("复核端口：内置 SqlWardrobeReview")
    return SqlWardrobeReview(wardrobe)


# --------------------------------------------------------------------------- #
# 任务处理函数（骨架自己的 + 契约占位）
# --------------------------------------------------------------------------- #
def _register_own_handlers(services: Services) -> None:
    """我的：多日规划（真实实现）。"""
    services.jobs.register(JobType.plan, _plan_handler(services))
    services.handlers[JobType.plan.value] = "guozijun"


def _register_mock_handlers(services: Services) -> None:
    """别人的：模块没接上时才装契约占位。"""
    from app.api.mock_handlers import MOCK_HANDLERS

    for job_type, factory in MOCK_HANDLERS.items():
        if services.jobs.has_handler(job_type):
            continue
        services.jobs.register(job_type, factory(services))
        services.handlers[job_type] = "mock"


def _plan_handler(services: Services):
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("querying_weather")
        result = await services.planning.build(
            user_id=ctx.user_id,
            city=str(ctx.param("city") or ""),
            days=list(ctx.param("days") or []),
            max_items=int(ctx.param("max_items") or 1),
            warnings=ctx.warnings,
        )
        ctx.set_stage("saving_plan")
        return result.model_dump(mode="json")

    return handler
