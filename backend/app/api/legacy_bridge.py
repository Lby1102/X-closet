"""刘博远模块（``app.liuboyuan``）的桥接适配器。

他的 PR 把自己的业务做完了，但故意留了四个接入点等骨架：
    * ``ImageStore``  —— ``add / get / content``（本项目的 ``ImageService`` 已满足）；
    * ``JobRunner``   —— ``submit / register / get`` + ``JobContext``（本项目的 ``JobService``）；
    * ``Api.dispatch``—— 挂到 FastAPI 路由（见 ``http_server.py`` 的头注释）；
    * ``app.shared``  —— 同名 Pydantic 模型（本项目的 ``app/shared/models.py``）。

本文件只做第一件事：把**他的任务处理函数接到我的任务框架上**。接法很薄 ——
他的 ``recognition.analyze`` 返回 ``{image_id, tags}``，正好就是 02 的 Job.result，
异常也带 ``code/message/retryable``，我的 ``JobService._to_job_error`` 能直接识别。

为什么只接 ``garment_analysis``：
    * 他的趋势采集需要 ``TREND_SOURCES`` 配置与真实外网抓取，骨架阶段留 Mock；
    * 他的记忆更新需要反馈记录源，等他与何梓森对接后再接。
两者都只是加三行代码的事，模式已经验证。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from app.guozijun.jobs import JobContext

__all__ = ["BRIDGED_TYPES", "build_handlers", "is_enabled"]

logger = logging.getLogger(__name__)

#: 目前接过来的任务类型；扩到全量只需在这里加名字 + 下面加一个闭包
BRIDGED_TYPES: tuple[str, ...] = ("garment_analysis",)


def is_enabled() -> bool:
    value = os.environ.get("XCLOSET_LIUBOYUAN_BRIDGE", "1").strip().lower()
    return value not in {"0", "false", "off", "no"}


def build_handlers(services: Any) -> dict[str, Any]:
    """构造可注册到 ``JobService`` 的 handler 字典；对方模块不可用时返回空字典。"""
    if not is_enabled():
        logger.info("XCLOSET_LIUBOYUAN_BRIDGE 已关闭，任务处理函数使用契约占位实现")
        return {}

    try:
        from app.liuboyuan.container import build_services as build_liuboyuan_services
    except Exception as exc:  # pragma: no cover - 他的模块未合入 main 时的正常分支
        logger.info("未找到 app.liuboyuan，跳过桥接：%s", exc)
        return {}

    try:
        # 关键：把**我的** ImageService 交给他当 ImageStore。
        # 他的识别/衣橱会调用 add/get/content，签名与我的实现一致。
        liuboyuan = build_liuboyuan_services(image_store=services.images)
    except Exception as exc:  # pragma: no cover - 接口漂移
        logger.warning("刘博远模块装配失败，继续使用占位实现：%s", exc)
        return {}

    handlers: dict[str, Any] = {}

    async def garment_analysis(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("calling_vision_api")
        result = await liuboyuan.recognition.analyze(
            ctx.user_id, str(ctx.param("image_id") or "")
        )
        ctx.set_stage("saving_result")
        return dict(result)

    handlers["garment_analysis"] = garment_analysis
    logger.info("已把刘博远的识别实现接到任务框架（garment_analysis）")
    return handlers
