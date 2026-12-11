"""何梓森负责的端点（02），统一挂在 ``/api/v1`` 下。

    GET  /preferences         -> 200 Preferences                  读基础偏好
    PUT  /preferences         -> 200 Preferences                  写基础偏好
    POST /feedback            -> 201 {feedback_id, memory_job_id} 收藏/点踩，触发记忆更新
    POST /assistant/route     -> 200 AssistantRouteResponse       意图路由
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, status

from app.core.deps import get_current_user, get_jobs
from app.hezisen import feedback as feedback_svc
from app.hezisen import preferences as pref_svc
from app.hezisen.routing import route as route_intent
from app.shared.models import (
    AssistantRouteRequest,
    AssistantRouteResponse,
    Envelope,
    FeedbackCreateRequest,
    FeedbackCreated,
    Preferences,
    PreferencesUpdateRequest,
)

router = APIRouter(tags=["何梓森"])
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _envelope(request: Request, data: Any) -> dict[str, Any]:
    return {"data": data, "request_id": getattr(request.state, "request_id", "")}


@router.get(
    "/preferences",
    response_model=Envelope[Preferences],
    summary="读基础偏好（显式风格与禁忌）",
)
async def get_preferences(
    request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    data = pref_svc.get_preferences(request.app.state.db, user_id)
    return _envelope(request, data)


@router.put(
    "/preferences",
    response_model=Envelope[Preferences],
    summary="写基础偏好（整体替换）",
)
async def put_preferences(
    payload: PreferencesUpdateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    data = pref_svc.put_preferences(
        request.app.state.db, user_id, payload.liked_styles, payload.avoid_tags
    )
    return _envelope(request, data)


@router.post(
    "/feedback",
    status_code=status.HTTP_201_CREATED,
    response_model=Envelope[FeedbackCreated],
    summary="收藏/点踩搭配，触发偏好记忆更新（幂等）",
)
async def create_feedback(
    payload: FeedbackCreateRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
) -> dict[str, Any]:
    data = await feedback_svc.create_feedback(
        request.app.state.db,
        get_jobs(request),
        user_id,
        outfit_id=payload.outfit_id,
        action=payload.action,
        reason=payload.reason,
        idempotency_key=idempotency_key,
    )
    return _envelope(request, data)


@router.post(
    "/assistant/route",
    response_model=Envelope[AssistantRouteResponse],
    summary="意图路由：分发到衣橱/推荐/试穿/规划，缺条件补问",
)
async def assistant_route(
    payload: AssistantRouteRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    data = await route_intent(payload, request.app.state.settings)
    return _envelope(request, data)
