"""FastAPI 应用装配。

一条命令起服务：

    cd backend
    .venv\\Scripts\\python -m uvicorn app.main:app --reload --port 8000

然后 ``http://127.0.0.1:8000/docs`` 可以调全部 17 个端点，``/openapi.json`` 由
``app/shared`` 的模型自动生成（01 文档要求的交付物）。

为什么视图函数返回 dict 而不是 ``JSONResponse``：``response_model`` 会按共享模型
校验并裁剪一遍，等于给每个端点加了一道契约测试 —— 字段写错会直接 500，而不是悄悄
返回一个前端读不懂的结构。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import contract_routes
from app.core.config import Settings, get_settings
from app.core.envelope import error_payload, new_request_id
from app.core.errors import CODES, ApiError
from app.guozijun import router as core_router
from app.guozijun.bootstrap import Services, build_services
from app.hezisen import router as hezisen_router
from app.shared.models import API_PREFIX, JobError

__all__ = ["create_app"]

logger = logging.getLogger(__name__)


def _type_name(value: Any) -> str | None:
    return type(value).__name__ if value is not None else None


def create_app(
    settings: Settings | None = None,
    *,
    services: Services | None = None,
    start_worker: bool = True,
) -> FastAPI:
    """构造应用；测试可以传入自己的 ``settings`` 拿到完全独立的一套（含 SQLite 文件）。"""
    conf = settings or get_settings()
    bundle = services or build_services(conf, start_worker=start_worker)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if bundle.worker is not None:
            bundle.worker.start()
            logger.info("后台 Worker 已启动（backend=%s）", conf.job_backend)
        try:
            yield
        finally:
            if bundle.worker is not None:
                await bundle.worker.stop()
            await bundle.weather.aclose()
            bundle.close()

    app = FastAPI(
        title=conf.app_name,
        version=conf.version,
        description=(
            "X Closet v1 后端。共享模型见 `app/shared/models.py`；"
            "标注「契约占位（Mock）」的端点由对应负责人替换实现。"
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    app.state.settings = conf
    app.state.services = bundle
    app.state.db = bundle.db

    _install_middleware(app)
    _install_error_handlers(app)

    # ---- 路由 ---------------------------------------------------------- #
    app.include_router(core_router.router, prefix=API_PREFIX)          # 郭子骏：上传/Job/规划
    app.include_router(hezisen_router.router, prefix=API_PREFIX)       # 何梓森：偏好/反馈/路由
    app.include_router(contract_routes.router, prefix=API_PREFIX)     # 剩余占位（真实模块未接）

    # ---- 静态图片 ------------------------------------------------------ #
    media_root = Path(conf.resolved_media_root)
    media_root.mkdir(parents=True, exist_ok=True)
    app.mount(
        conf.media_url_prefix,
        StaticFiles(directory=str(media_root)),
        name="media",
    )

    @app.get("/healthz", tags=["运维"], summary="健康检查（装配结果一目了然）")
    async def healthz() -> dict[str, Any]:
        """联调时先看这里：谁在处理任务、衣橱/复核/推荐各接的是哪套实现。"""
        embedding_info = {}
        if bundle.wardrobe is not None and hasattr(bundle.wardrobe, 'embedder'):
            embedder = bundle.wardrobe.embedder
            embedding_info = {
                "model": getattr(embedder, 'model', 'unknown'),
                "dimension": getattr(embedder, 'dimension', 0),
            }
        return {
            "status": "ok",
            "version": conf.version,
            "job_backend": conf.job_backend,
            "handlers": bundle.handlers,
            "assembly": {
                "wardrobe": _type_name(bundle.wardrobe),
                "review": _type_name(bundle.review),
                "recommendation": _type_name(bundle.recommendation),
                "memory": _type_name(bundle.memory),
                "trends": _type_name(bundle.trends),
                "closet": _type_name(bundle.closet),
            },
            "capabilities": {
                "recognition": "model" if conf.vision_enabled else "heuristic",
                "recommendation": conf.recommendation_backend,
                "context": conf.context_backend,
                "visual_review": conf.visual_review_enabled,
                "trend_search": conf.trend_search_backend,
                "trend_extraction": conf.trend_extraction_backend,
                "tryon": conf.tryon_provider,
            },
            "weather_fixtures": conf.weather_fixtures or "live",
            "embedding": embedding_info if embedding_info else None,
        }

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    return app


def _install_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def _request_id(request: Request, call_next):  # noqa: ANN001, ANN202
        """02：每个响应带 request_id，用于串联日志定位问题。"""
        rid = request.headers.get("X-Request-Id") or new_request_id()
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        rid = getattr(request.state, "request_id", "") or new_request_id()
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.to_error(), rid),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """02：字段无效 → 422；把 pydantic 的错误压成一句可读的话。"""
        rid = getattr(request.state, "request_id", "") or new_request_id()
        details = "; ".join(
            f"{'.'.join(str(part) for part in item.get('loc', ())[1:]) or 'body'}: "
            f"{item.get('msg', '')}"
            for item in exc.errors()
        )
        error = JobError(
            code=CODES.INVALID_INPUT, message=f"请求字段无效：{details}", retryable=False
        )
        return JSONResponse(status_code=422, content=error_payload(error, rid))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """把框架级 HTTP 错误（未知路径等）也收敛成 02 的 error 包装。"""
        rid = getattr(request.state, "request_id", "") or new_request_id()
        code = CODES.NOT_FOUND if exc.status_code == 404 else CODES.INVALID_INPUT
        if exc.status_code >= 500:
            code = CODES.TASK_FAILED
        error = JobError(code=code, message=str(exc.detail), retryable=False)
        return JSONResponse(status_code=exc.status_code, content=error_payload(error, rid))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # pragma: no cover
        rid = getattr(request.state, "request_id", "") or new_request_id()
        logger.exception("未处理异常 request_id=%s path=%s", rid, request.url.path)
        error = JobError(
            code=CODES.TASK_FAILED,
            message="服务暂时无法完成请求",
            retryable=False,
        )
        return JSONResponse(
            status_code=500, content=error_payload(error, rid),
            headers={"X-Request-Id": rid},
        )


#: API 入口不启用进程内 Worker；``app.guozijun.worker`` 是独立 Worker 进程。
app = create_app(start_worker=False)
