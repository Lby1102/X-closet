"""02 契约里「非我负责、且真实模块还没接上」的端点 —— 契约占位实现（Mock）。

真实模块已经接上的端点不在这里：

    /preferences、/feedback、/assistant/route   -> app/hezisen/router.py（何梓森）
    /garments*、/inspirations*                  -> app/api/legacy_bridge.py（刘博远）
    /recommendations*                           -> app/tangruibin（唐睿彬）
    /tryons                                     -> 占位（徐宇飞 PR 未合并）

这里剩下的都是**还没有真实实现**的端点，负责人在自己的模块里落地后，
按「注册 handler / 挂 router」的方式替换，前端零改动。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.core.deps import get_current_user, get_images, get_jobs, get_services
from app.core.errors import ApiError, InvalidInput, NotFound
from app.db import repositories as repo
from app.shared.models import (
    AnalyzeGarmentRequest,
    CollectInspirationsRequest,
    CreateGarmentRequest,
    CreateInspirationRequest,
    Envelope,
    Garment,
    Inspiration,
    Items,
    Job,
    Recommendation,
    RecommendationCreateRequest,
    TryOnCreateRequest,
    UpdateGarmentRequest,
)

router = APIRouter(tags=["契约占位（Mock）· 真实负责人见 docstring"])

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _envelope(request: Request, data: Any) -> dict[str, Any]:
    return {"data": data, "request_id": getattr(request.state, "request_id", "")}


def _wardrobe(request: Request) -> Any:
    """刘博远的 WardrobeService（装配在 ``Services.wardrobe``）；缺失时返回 None。"""
    return getattr(get_services(request), "wardrobe", None)


def _as_api_error(exc: Exception) -> ApiError:
    """把模块的业务错误（带 code/status_code/message）收敛成 02 的错误结构。"""
    if isinstance(exc, ApiError):
        return exc
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None) or str(exc)
    status_code = getattr(exc, "status_code", None)
    return ApiError(
        message,
        code=code if isinstance(code, str) else None,
        status_code=status_code if isinstance(status_code, int) else None,
        retryable=bool(getattr(exc, "retryable", False)),
    )


async def _submit(
    request: Request,
    *,
    user_id: str,
    path: str,
    job_type: str,
    params: dict[str, Any],
    idempotency_key: str | None,
) -> Job:
    jobs = get_jobs(request)
    return await jobs.submit(
        user_id=user_id,
        path=path,
        job_type=job_type,
        params=params,
        idempotency_key=idempotency_key,
    )


# --------------------------------------------------------------------------- #
# 刘博远：识别与衣橱
# --------------------------------------------------------------------------- #
@router.post(
    "/garments:analyze",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Envelope[Job],
    summary="识别单件服装（刘博远；此处为契约占位）",
)
async def analyze_garment(
    payload: AnalyzeGarmentRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    images = get_images(request)
    await images.get(user_id, payload.image_id)  # 02：图片不存在提交阶段就 404
    job = await _submit(
        request,
        user_id=user_id,
        path="/api/v1/garments:analyze",
        job_type="garment_analysis",
        params={"image_id": payload.image_id},
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)


@router.post(
    "/garments",
    status_code=status.HTTP_201_CREATED,
    response_model=Envelope[Garment],
    summary="确认入库（刘博远；此处为契约占位）",
)
async def create_garment(
    payload: CreateGarmentRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """确认入库：走刘博远的 ``WardrobeService.create``（唯一写入口，写 garments 表）。"""
    wardrobe = _wardrobe(request)
    if wardrobe is not None:
        try:
            garment = await wardrobe.create(user_id, payload.image_id, payload.tags)
        except Exception as exc:
            raise _as_api_error(exc) from exc
        return _envelope(request, garment)

    images = get_images(request)
    image = await images.get(user_id, payload.image_id)
    garment = repo.create_garment(
        request.app.state.db, user_id, payload.image_id, image.image_url, payload.tags
    )
    return _envelope(request, garment)


@router.get(
    "/garments",
    response_model=Envelope[Items[Garment]],
    summary="查询衣橱（刘博远；此处为契约占位）",
)
async def list_garments(
    request: Request,
    user_id: str = Depends(get_current_user),
    category: str | None = Query(default=None),
) -> dict[str, Any]:
    wardrobe = _wardrobe(request)
    if wardrobe is not None:
        try:
            items = await wardrobe.list(user_id, category)
        except Exception as exc:
            raise _as_api_error(exc) from exc
        return _envelope(request, Items[Garment](items=items))

    items = repo.list_garments(request.app.state.db, user_id, category)
    return _envelope(request, Items[Garment](items=items))


@router.patch(
    "/garments/{garment_id}",
    response_model=Envelope[Garment],
    summary="改标签（刘博远；此处为契约占位）",
)
async def update_garment(
    garment_id: str,
    payload: UpdateGarmentRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    wardrobe = _wardrobe(request)
    if wardrobe is not None:
        try:
            garment = await wardrobe.patch(user_id, garment_id, payload.tags)
        except Exception as exc:
            raise _as_api_error(exc) from exc
        return _envelope(request, garment)

    garment = repo.update_garment_tags(
        request.app.state.db, user_id, garment_id, payload.tags
    )
    if garment is None:
        raise NotFound(f"衣物不存在：{garment_id}")
    return _envelope(request, garment)


# --------------------------------------------------------------------------- #
# 刘博远：喜好图与趋势采集
# --------------------------------------------------------------------------- #
@router.post(
    "/inspirations",
    status_code=status.HTTP_201_CREATED,
    response_model=Envelope[Inspiration],
    summary="收藏喜好图（刘博远；此处为契约占位）",
)
async def create_inspiration(
    payload: CreateInspirationRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    images = get_images(request)
    image = await images.get(user_id, payload.image_id)
    saved = repo.create_inspiration(
        request.app.state.db,
        user_id,
        image_id=payload.image_id,
        image_url=image.image_url,
        tags=payload.tags,
        source_url=payload.source_url,
    )
    return _envelope(request, saved)


@router.get(
    "/inspirations",
    response_model=Envelope[Items[Inspiration]],
    summary="喜好图列表（刘博远；此处为契约占位）",
)
async def list_inspirations(
    request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    items = repo.list_inspirations(request.app.state.db, user_id)
    return _envelope(request, Items[Inspiration](items=items))


@router.post(
    "/inspirations:collect",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Envelope[Job],
    summary="采集趋势案例（刘博远；此处为契约占位）",
)
async def collect_inspirations(
    payload: CollectInspirationsRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    job = await _submit(
        request,
        user_id=user_id,
        path="/api/v1/inspirations:collect",
        job_type="inspiration_collection",
        params={
            "style": payload.style,
            "season": payload.season.value if payload.season else None,
        },
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)


# --------------------------------------------------------------------------- #
# 唐睿彬：推荐
# --------------------------------------------------------------------------- #
@router.post(
    "/recommendations",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Envelope[Job],
    summary="按场景/参考图推荐（唐睿彬；此处为契约占位）",
)
async def create_recommendation(
    payload: RecommendationCreateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    if payload.reference_image_id:
        await get_images(request).get(user_id, payload.reference_image_id)
    job = await _submit(
        request,
        user_id=user_id,
        path="/api/v1/recommendations",
        job_type="recommendation",
        params=payload.model_dump(mode="json"),
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)


@router.get(
    "/recommendations/{recommendation_id}",
    response_model=Envelope[Recommendation],
    summary="读推荐结果（唐睿彬；此处为契约占位）",
)
async def get_recommendation(
    recommendation_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    result = repo.get_recommendation(request.app.state.db, user_id, recommendation_id)
    if result is None:
        raise NotFound(f"推荐不存在：{recommendation_id}")
    return _envelope(request, result)


# --------------------------------------------------------------------------- #
# 徐宇飞：虚拟试穿
# --------------------------------------------------------------------------- #
@router.post(
    "/tryons",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Envelope[Job],
    summary="虚拟试穿（徐宇飞；此处为契约占位）",
)
async def create_tryon(
    payload: TryOnCreateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    await get_images(request).get(user_id, payload.person_image_id)
    outfit = repo.get_outfit(request.app.state.db, user_id, payload.outfit_id)
    if outfit is None:
        raise NotFound(f"搭配不存在：{payload.outfit_id}")
    if payload.garment_id not in outfit.garment_ids:
        raise InvalidInput("garment_id 必须出现在 outfit_id 中")
    garment = repo.get_garment(request.app.state.db, user_id, payload.garment_id)
    if garment is None or getattr(garment.tags.category, "value", garment.tags.category) != "top":
        raise InvalidInput("试穿仅支持已保存搭配中的上衣")
    job = await _submit(
        request,
        user_id=user_id,
        path="/api/v1/tryons",
        job_type="tryon",
        params=payload.model_dump(mode="json"),
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)
