"""反馈业务（02 · ``POST /feedback``）。

03 约定：
    * 先等搭配已保存：``outfit_id`` 不存在 → 404；
    * 同一事务保存 Feedback 与记忆 Job，以唯一键去重；
    * 反馈入库后立即返回 ``{feedback_id, memory_job_id}``；
    * 同一反馈重复提交只产生一个记忆任务（幂等键 ``<key>::memory``）。

``memory_update`` 的真实权重计算由刘博远实现（骨架阶段为占位 handler，会随他的
PR 合入自动切换，见 ``app.guozijun.bootstrap``）。何梓森只负责：把反馈落库、
把记忆任务投递出去，并把 ``memory_job_id`` 交给前端轮询。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.db import Database
from app.core.errors import NotFound
from app.db import repositories as repo
from app.guozijun.jobs import JobService
from app.shared.models import FeedbackAction, FeedbackCreated, JobStatus, Outfit

__all__ = ["create_feedback"]


def _style_tags_from_outfit(
    db: Database,
    user_id: str,
    outfit: Outfit,
    *,
    session: Session | None = None,
) -> list[str]:
    """取搭配的 ``style_tags``，供 ``memory.update`` 按标签计权。

    搭配只存 ``garment_ids``，标签挂在单品上，因此逐个取单品后合并去重；
    单品已被删除时跳过（不阻断反馈入库）。
    """
    merged: list[str] = []
    for garment_id in outfit.garment_ids:
        garment = repo.get_garment(db, user_id, garment_id, session=session)
        if garment is None:
            continue
        for tag in garment.tags.style_tags:
            value = str(tag).strip()
            if value and value not in merged:
                merged.append(value)
    return merged


async def create_feedback(
    db: Database,
    jobs: JobService,
    user_id: str,
    *,
    outfit_id: str,
    action: FeedbackAction,
    reason: str | None,
    idempotency_key: str | None,
) -> FeedbackCreated:
    # 03：先等搭配已保存；反馈行与记忆 Job 在同一个事务里提交
    with db.session() as session:
        outfit = repo.get_outfit(db, user_id, outfit_id, session=session)
        if outfit is None:
            raise NotFound(f"搭配不存在：{outfit_id}")

        # 幂等去重：同一用户同一 Idempotency-Key 只入库一次（repo 内唯一键兜底）
        saved = repo.create_feedback(
            db,
            user_id,
            outfit_id=outfit_id,
            action=action.value,
            reason=reason,
            style_tags=_style_tags_from_outfit(
                db, user_id, outfit, session=session
            ),
            idempotency_key=idempotency_key,
            session=session,
        )

        # 03：反馈入库后创建记忆任务；同一反馈重复提交只产生一个记忆任务
        key = (idempotency_key or f"fb-{saved.feedback_id}").strip()
        job = await jobs.submit(
            user_id=user_id,
            path="/api/v1/feedback#memory",
            job_type="memory_update",
            params={"feedback_id": saved.feedback_id, "outfit_id": outfit_id},
            idempotency_key=f"{key}::memory",
            session=session,
        )

    # 事务已提交，才把 queued 任务交给执行后端（投递失败由框架补发）
    if job.status == JobStatus.queued:
        jobs.dispatch_safely(job.job_id)

    return FeedbackCreated(
        feedback_id=saved.feedback_id, memory_job_id=job.job_id
    )
