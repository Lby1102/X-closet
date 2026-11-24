"""服务装配：一个对象持有全部服务，``create_app()`` 与 Worker 共用。

分工（01 文档）：
    * 郭子骏负责**通用任务存取与 Worker 框架**，各功能负责人实现**任务处理函数**；
    * 所以这里只装配框架与我的四块，其他模块的 handler 由他们自己 ``register``。

骨架阶段为让前端能跑通全链路，14 个非我负责的端点先注册**契约占位实现**（MOCK）；
刘博远的 ``app.liuboyuan`` 存在时，``garment_analysis`` 会自动切换到他的真实实现，
不需要改任何代码 —— 这就是「接入点」。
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
    #: job_type -> 实现来源（"liuboyuan" / "mock" / "guozijun"），联调时一眼看出接了谁
    handlers: dict[str, str] = field(default_factory=dict)

    def close(self) -> None:
        self.db.dispose()


def build_services(
    settings: Settings | None = None, *, start_worker: bool = False
) -> Services:
    """装配框架 + 我的四块，并注册全部任务处理函数。"""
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
    _register_handlers(services)

    if start_worker and conf.job_backend == "polling":
        # 惰性导入：worker 模块会 import 本文件，顶层导入会让 `python -m app.guozijun.worker`
        # 触发 runpy 的重复加载警告
        from app.guozijun.worker import WorkerLoop

        services.worker = WorkerLoop(services, conf)
    return services


# --------------------------------------------------------------------------- #
# 任务处理函数
# --------------------------------------------------------------------------- #
def _register_handlers(services: Services) -> None:
    from app.api.mock_handlers import MOCK_HANDLERS

    # 我的：多日规划（真实实现）
    services.jobs.register(JobType.plan, _plan_handler(services))
    services.handlers[JobType.plan.value] = "guozijun"

    # 别人的：先装契约占位，刘博远的模块在就换成他的真实实现
    bridged = _try_bridge(services)
    for job_type, factory in MOCK_HANDLERS.items():
        if job_type in bridged:
            continue
        services.jobs.register(job_type, factory(services))
        services.handlers[job_type] = "mock"
    for job_type, handler in bridged.items():
        services.jobs.register(job_type, handler)
        services.handlers[job_type] = "liuboyuan"


def _try_bridge(services: Services) -> dict[str, Any]:
    try:
        from app.api.legacy_bridge import build_handlers

        handlers = build_handlers(services)
    except Exception as exc:  # pragma: no cover - 对方模块缺失/接口漂移
        logger.info("未启用刘博远模块桥接：%s", exc)
        return {}
    if handlers:
        logger.info("已桥接刘博远模块的任务类型：%s", ", ".join(sorted(handlers)))
    return handlers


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
