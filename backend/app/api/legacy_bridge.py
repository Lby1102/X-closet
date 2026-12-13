"""刘博远模块（``app.liuboyuan``）的桥接装配 —— 统一数据源的落地点。

他的 PR（#1）把识别 / 衣橱 / 趋势 / 记忆都做完了，但默认用进程内 Mock 存储，并显式留了
端口等骨架落地。本文件把**骨架的真实实现**注入进去：

    ImageStore          -> app.guozijun.images.ImageService（SQL 元数据 + 本地磁盘）
    GarmentRepository   -> app.integration.sql_storage.SqlGarmentRepository（garments 表）
    PreferencesSource   -> profiles.explicit（PUT /preferences 写的那一行）
    ProfileStore        -> profiles（版本 CAS，记忆 Job 的事务）
    FeedbackSource      -> feedbacks（POST /feedback 写的那一行）
    inspirations        -> inspirations 表（最近三张喜好图）

装配结果写回骨架的 ``Services``（wardrobe / closet / recognition / memory / trends），
推荐编排与复核都从这里取服务，所以「入库查询 → 推荐 → 复核」读到同一个 ``garment_id``。

任务处理函数：``garment_analysis`` / ``memory_update`` / ``inspiration_collection``。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from app.guozijun.jobs import JobContext

__all__ = ["BRIDGED_TYPES", "build_handlers", "build_module", "is_enabled"]

logger = logging.getLogger(__name__)

#: 接过来的任务类型（其余仍是契约占位）
BRIDGED_TYPES: tuple[str, ...] = (
    "garment_analysis",
    "memory_update",
    "inspiration_collection",
)


def is_enabled() -> bool:
    value = os.environ.get("XCLOSET_LIUBOYUAN_BRIDGE", "1").strip().lower()
    return value not in {"0", "false", "off", "no"}


def build_module(services: Any) -> Any | None:
    """用骨架的 SQL/图片存储装配刘博远模块；模块不可用时返回 ``None``。"""
    if not is_enabled():
        logger.info("XCLOSET_LIUBOYUAN_BRIDGE 已关闭，任务处理函数使用契约占位实现")
        return None

    try:
        from app.liuboyuan.container import build_services as build_liuboyuan_services
    except Exception as exc:  # pragma: no cover - 模块未合入 main 时的正常分支
        logger.info("未找到 app.liuboyuan，跳过桥接：%s", exc)
        return None

    from app.integration.sql_storage import (
        SqlFeedbackSource,
        SqlGarmentRepository,
        SqlInspirationsAdapter,
        SqlPreferencesSource,
        SqlProfileStore,
    )

    from app.integration.sql_trends import SqlTrendRepository
    from app.liuboyuan.vision_api import build_vision_analyzer
    from app.liuboyuan.embedding_api import build_embedder

    embedder = build_embedder(services.settings)
    logger.info(
        "嵌入向量配置：provider=%s, model=%s, dimension=%d, device=%s",
        services.settings.embedding_provider,
        embedder.model,
        embedder.dimension,
        services.settings.embedding_device,
    )

    vectors = None
    if services.db.engine.dialect.name == "postgresql":
        from app.integration.pg_vectors import PgGarmentVectorStore

        vectors = PgGarmentVectorStore(services.db, model=embedder.model)

    text_embedder = None
    extractor = None
    if services.settings.trend_search_backend == "clip":
        from app.liuboyuan.text_embedding import LocalClipTextEmbedder
        text_embedder = LocalClipTextEmbedder(services.settings.embedding_device)
    if services.settings.trend_extraction_backend == "model":
        from app.liuboyuan.model_trends import build_model_style_extractor
        extractor = build_model_style_extractor(services.settings)

    try:
        module = build_liuboyuan_services(
            image_store=services.images,
            vision=build_vision_analyzer(services.settings),
            embedder=embedder,
            vectors=vectors,
            wardrobe_repository=SqlGarmentRepository(services.db),
            preferences=SqlPreferencesSource(services.db),
            inspirations=SqlInspirationsAdapter(services.db),
            feedback=SqlFeedbackSource(services.db),
            profile_store=SqlProfileStore(services.db),
            trend_repository=SqlTrendRepository(services.db, text_embedder=text_embedder),
            extractor=extractor,
        )
    except Exception as exc:  # pragma: no cover - 接口漂移
        logger.warning("刘博远模块装配失败，继续使用占位实现：%s", exc)
        return None

    logger.info("已用 SQL 存储装配刘博远模块（衣橱/偏好/画像/反馈/喜好图）")
    return module


def build_handlers(services: Any, module: Any) -> dict[str, Any]:
    """构造可注册到 ``JobService`` 的 handler 字典（失败信息带 code/message/retryable）。"""

    async def garment_analysis(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("calling_vision_api")
        result = await module.recognition.analyze(
            ctx.user_id, str(ctx.param("image_id") or "")
        )
        ctx.set_stage("saving_result")
        return dict(result)

    async def memory_update(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("loading_feedback")
        result = await module.memory.update(
            ctx.user_id, str(ctx.param("feedback_id") or "")
        )
        ctx.set_stage("saving_profile")
        return dict(result)

    async def inspiration_collection(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("collecting_sources")
        collected = await module.trends.collect(
            ctx.user_id,
            str(ctx.param("style") or ""),
            ctx.param("season"),
        )
        for warning in getattr(collected, "warnings", []) or []:
            ctx.add_warning(warning)
        ctx.set_stage("saving_result")
        if hasattr(collected, "as_job_result"):
            return dict(collected.as_job_result())
        return {"added_count": 0}

    handlers: dict[str, Any] = {
        "garment_analysis": garment_analysis,
        "memory_update": memory_update,
        "inspiration_collection": inspiration_collection,
    }
    logger.info("已把刘博远模块接到任务框架：%s", ", ".join(sorted(handlers)))
    return handlers
