"""我负责的三个端点（02）。

    POST /api/v1/images          201 Image               上传图片
    GET  /api/v1/jobs/{job_id}   200 Job                 查询任务（含失败与超时）
    POST /api/v1/plans           202 Job                 多日规划（result 为 Plan）

其余 14 个端点由各模块负责人实现，骨架阶段见 ``app/api/contract_routes.py``。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Header, Request, UploadFile, status

from app.core.deps import get_current_user, get_images, get_jobs
from app.guozijun.images import ensure_within_limit
from app.shared.models import Envelope, Image, Job, PlanCreateRequest

router = APIRouter(tags=["郭子骏"])

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _envelope(request: Request, data: Any) -> dict[str, Any]:
    return {"data": data, "request_id": getattr(request.state, "request_id", "")}


@router.post(
    "/images",
    status_code=status.HTTP_201_CREATED,
    response_model=Envelope[Image],
    summary="上传图片（multipart/form-data，字段名 file）",
)
async def upload_image(
    request: Request,
    file: Annotated[UploadFile, File(description="JPEG 或 PNG，单张上限 10 MB")],
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """02：JPEG / PNG，≤ 10 MB；超限 413，无法解码 422。"""
    # 先按声明长度挡掉超大文件，避免把 10 MB 以上读进内存
    max_bytes = request.app.state.settings.max_image_bytes
    ensure_within_limit(getattr(file, "size", None), max_bytes)
    # 即使 size 不可用，也只读取上限 + 1 字节，再按实际长度拒绝。
    data = await file.read(max_bytes + 1)
    image = await get_images(request).add(
        user_id, data, content_type=file.content_type
    )
    return _envelope(request, image)


@router.get(
    "/jobs/{job_id}",
    response_model=Envelope[Job],
    summary="查询任务状态；失败时读 error 字段（仍返回 200）",
)
async def get_job(
    job_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    job = await get_jobs(request).get(user_id, job_id)
    return _envelope(request, job)


@router.post(
    "/plans",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Envelope[Job],
    summary="多日穿搭规划（days 1–7 项，按 max_items 限制打包件数）",
)
async def create_plan(
    payload: PlanCreateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    job = await get_jobs(request).submit(
        user_id=user_id,
        path="/api/v1/plans",
        job_type="plan",
        params=payload.model_dump(mode="json"),
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)
