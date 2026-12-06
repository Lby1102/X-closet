"""02 契约的 14 个「非我负责」端点 —— 契约占位实现（Mock）。

存在目的：骨架 PR 合并后，徐宇飞可以立刻接页面，唐睿彬/何梓森/刘博远可以按 Mock 开发，
不必等真实实现齐了才有接口可调。每个端点都标注了真实负责人，替换方式是**换掉路由背后
的服务调用**，请求/响应模型一律来自 ``app.shared``，不动契约。

真实负责人替换时的两种做法：
    1. 任务类端点：保留路由，把 handler 注册换成真实实现（推荐，前端零改动）；
    2. 同步类端点：把 ``repo.*`` 换成各自 module 的服务调用。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.core.deps import get_current_user, get_images, get_jobs, get_services
from app.core.errors import ApiError, InvalidInput, NotFound
from app.db import repositories as repo
from app.shared.models import (
    AnalyzeGarmentRequest,
    AssistantAction,
    AssistantRouteRequest,
    AssistantRouteResponse,
    CollectInspirationsRequest,
    CreateGarmentRequest,
    CreateInspirationRequest,
    Envelope,
    FeedbackCreateRequest,
    FeedbackCreated,
    Garment,
    Inspiration,
    Items,
    Job,
    Preferences,
    PreferencesUpdateRequest,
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
# 何梓森：基础偏好
# --------------------------------------------------------------------------- #
@router.get(
    "/preferences",
    response_model=Envelope[Preferences],
    summary="读偏好（何梓森；此处为契约占位）",
)
async def get_preferences(
    request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    return _envelope(request, repo.get_preferences(request.app.state.db, user_id))


@router.put(
    "/preferences",
    response_model=Envelope[Preferences],
    summary="写偏好（何梓森；此处为契约占位）",
)
async def put_preferences(
    payload: PreferencesUpdateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    saved = repo.put_preferences(
        request.app.state.db, user_id, payload.liked_styles, payload.avoid_tags
    )
    return _envelope(request, saved)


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
    job = await _submit(
        request,
        user_id=user_id,
        path="/api/v1/tryons",
        job_type="tryon",
        params=payload.model_dump(mode="json"),
        idempotency_key=idempotency_key,
    )
    return _envelope(request, job)


# --------------------------------------------------------------------------- #
# 何梓森：反馈
# --------------------------------------------------------------------------- #
@router.post(
    "/feedback",
    status_code=status.HTTP_201_CREATED,
    response_model=Envelope[FeedbackCreated],
    summary="收藏/点踩（何梓森；此处为契约占位）",
)
async def create_feedback(
    payload: FeedbackCreateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    outfit = repo.get_outfit(request.app.state.db, user_id, payload.outfit_id)
    if outfit is None:
        raise NotFound(f"搭配不存在：{payload.outfit_id}")

    saved = repo.create_feedback(
        request.app.state.db,
        user_id,
        outfit_id=payload.outfit_id,
        action=payload.action.value,
        reason=payload.reason,
        idempotency_key=idempotency_key,
    )
    # 03：反馈入库后创建记忆任务；同一反馈重复提交只产生一个记忆任务
    key = (idempotency_key or f"fb-{saved.feedback_id}").strip()
    job = await get_jobs(request).submit(
        user_id=user_id,
        path="/api/v1/feedback#memory",
        job_type="memory_update",
        params={"feedback_id": saved.feedback_id, "outfit_id": payload.outfit_id},
        idempotency_key=f"{key}::memory",
    )
    return _envelope(request, FeedbackCreated(feedback_id=saved.feedback_id, memory_job_id=job.job_id))


# --------------------------------------------------------------------------- #
# 何梓森：意图路由
# --------------------------------------------------------------------------- #
_KEYWORDS: tuple[tuple[str, AssistantAction], ...] = (
    ("试穿", AssistantAction.tryon),
    ("规划", AssistantAction.plan),
    ("行程", AssistantAction.plan),
    ("出差", AssistantAction.plan),
    ("旅行", AssistantAction.plan),
    ("推荐", AssistantAction.recommend),
    ("穿什么", AssistantAction.recommend),
    ("搭配", AssistantAction.recommend),
    ("衣橱", AssistantAction.wardrobe),
    ("入库", AssistantAction.wardrobe),
    ("录入", AssistantAction.wardrobe),
)


@router.post(
    "/assistant/route",
    response_model=Envelope[AssistantRouteResponse],
    summary="意图路由（何梓森；此处为规则占位）",
)
async def assistant_route(
    payload: AssistantRouteRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    action = AssistantAction.clarify
    for keyword, candidate in _KEYWORDS:
        if keyword in payload.text:
            action = candidate
            break

    context = payload.context
    missing: list[str] = []
    if action in (AssistantAction.recommend, AssistantAction.plan):
        if context is None or not context.city:
            missing.append("city")
        if context is None or context.date is None:
            missing.append("date")
        if action is AssistantAction.recommend and (context is None or context.scene is None):
            missing.append("scene")
    if action is AssistantAction.tryon:
        missing.append("outfit_id")

    if action is AssistantAction.clarify or missing:
        question = _question_for(action, missing)
        result = AssistantRouteResponse(
            action=AssistantAction.clarify,
            arguments={},
            missing_fields=missing,
            question=question,
        )
    else:
        arguments: dict[str, Any] = {"text": payload.text}
        if context is not None:
            arguments.update(
                {key: value for key, value in context.model_dump(exclude_none=True).items()}
            )
        result = AssistantRouteResponse(
            action=action, arguments=arguments, missing_fields=[], question=None
        )
    return _envelope(request, result)


def _question_for(action: AssistantAction, missing: list[str]) -> str:
    labels = {"city": "城市", "date": "日期", "scene": "场景", "outfit_id": "想试穿哪套搭配"}
    if missing:
        return "请问" + "、".join(labels.get(item, item) for item in missing) + "是？"
    return "你想让我做什么：看衣橱、推荐搭配、试穿，还是做多日规划？"
