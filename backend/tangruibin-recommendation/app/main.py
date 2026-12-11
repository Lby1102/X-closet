from __future__ import annotations

import os
from contextvars import ContextVar
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from dotenv import load_dotenv

from app.job_store import IdempotencyConflict, JobStore
from app.routing import route_request
from app.schemas import (ApiEnvelope, ApiErrorBody, ApiErrorEnvelope, AssistantRouteRequest,
                        PlanRequest, RecommendationRequest)
from app.services import WorkflowError


request_id_var: ContextVar[str] = ContextVar("request_id", default="unknown")
load_dotenv()
app = FastAPI(title="X-Closet 多模态推荐模块", version="1.0.0",
              description="唐睿彬负责的推荐编排与上下文压缩演示模块。")
jobs = JobStore()
ALLOWED_USERS = {value.strip() for value in os.getenv("ALLOWED_USER_IDS", "demo-user").split(",") if value.strip()}


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request_id = request.headers.get("X-Request-Id") or f"req_{uuid4().hex[:12]}"
    token = request_id_var.set(request_id)
    try:
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response
    finally:
        request_id_var.reset(token)


def user_from_header(x_user_id: str | None) -> str:
    if not x_user_id or x_user_id not in ALLOWED_USERS:
        raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED", "message": "缺少或未知的 X-User-Id。"})
    return x_user_id


def envelope(data, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=ApiEnvelope(data=data, request_id=request_id_var.get()).model_dump(mode="json"))


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "HTTP_ERROR", "message": str(exc.detail)}
    body = ApiErrorEnvelope(error=ApiErrorBody(code=detail.get("code", "HTTP_ERROR"),
                                                message=detail.get("message", "请求失败")),
                            request_id=request_id_var.get())
    return JSONResponse(status_code=exc.status_code, content=body.model_dump(mode="json"))


@app.exception_handler(WorkflowError)
async def workflow_error_handler(request: Request, exc: WorkflowError):
    status = 409 if exc.code == "IDEMPOTENCY_CONFLICT" else 422 if exc.code in {
        "WARDROBE_EMPTY", "NO_VALID_OUTFIT", "PLAN_CONSTRAINT_UNSATISFIED"
    } else 502
    body = ApiErrorEnvelope(error=ApiErrorBody(code=exc.code, message=exc.message, retryable=exc.retryable),
                            request_id=request_id_var.get())
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    body = ApiErrorEnvelope(error=ApiErrorBody(code="INVALID_REQUEST", message="请求字段或业务条件无效。"),
                            request_id=request_id_var.get())
    return JSONResponse(status_code=422, content=body.model_dump(mode="json"))


@app.post("/api/v1/recommendations", status_code=202)
async def create_recommendation(payload: RecommendationRequest,
                                x_user_id: str | None = Header(default=None, alias="X-User-Id"),
                                idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    user_id = user_from_header(x_user_id)
    if not idempotency_key:
        raise HTTPException(status_code=422, detail={"code": "MISSING_IDEMPOTENCY_KEY", "message": "必须提供 Idempotency-Key。"})
    return await _submit_job("recommendation", "/api/v1/recommendations", payload,
                             user_id, idempotency_key)


async def _submit_job(job_type: str, path: str, payload, user_id: str, idempotency_key: str):
    try:
        job, _ = jobs.enqueue(
            user_id=user_id, path=path, job_type=job_type,
            params=payload.model_dump(mode="json"), key=idempotency_key,
            request_id=request_id_var.get(),
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail={"code": "IDEMPOTENCY_CONFLICT", "message": str(exc)}) from exc
    return envelope(job, 202)


@app.post("/api/v1/plans", status_code=202)
async def create_plan(payload: PlanRequest,
                      x_user_id: str | None = Header(default=None, alias="X-User-Id"),
                      idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    user_id = user_from_header(x_user_id)
    if not idempotency_key:
        raise HTTPException(status_code=422, detail={"code": "MISSING_IDEMPOTENCY_KEY", "message": "必须提供 Idempotency-Key。"})
    return await _submit_job("plan", "/api/v1/plans", payload, user_id, idempotency_key)


@app.get("/api/v1/jobs/{job_id}")
async def get_job(job_id: str, x_user_id: str | None = Header(default=None, alias="X-User-Id")):
    user_id = user_from_header(x_user_id)
    job = jobs.get(user_id, job_id)
    if not job:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "任务不存在。"})
    return envelope(job)


@app.get("/api/v1/recommendations/{recommendation_id}")
async def get_recommendation(recommendation_id: str, x_user_id: str | None = Header(default=None, alias="X-User-Id")):
    user_id = user_from_header(x_user_id)
    result = jobs.get_resource(user_id, "recommendation", recommendation_id)
    if not result:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "推荐记录不存在。"})
    return envelope(result)


@app.get("/api/v1/plans/{plan_id}")
async def get_plan(plan_id: str, x_user_id: str | None = Header(default=None, alias="X-User-Id")):
    user_id = user_from_header(x_user_id)
    result = jobs.get_resource(user_id, "plan", plan_id)
    if not result:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "规划记录不存在。"})
    return envelope(result)


@app.post("/api/v1/assistant/route")
async def assistant_route(payload: AssistantRouteRequest,
                          x_user_id: str | None = Header(default=None, alias="X-User-Id")):
    user_from_header(x_user_id)
    result = await route_request(payload)
    return envelope(result)


@app.get("/health")
async def health():
    return envelope({"status": "ok", "worker": "independent", "task_store": "sqlite"})

