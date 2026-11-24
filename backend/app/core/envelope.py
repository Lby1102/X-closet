"""响应包装：02 的 ``{data, request_id}`` / ``{error, request_id}``。"""

from __future__ import annotations

import uuid
from typing import Any, TypeVar

from app.shared.models import Envelope, JobError

__all__ = ["envelope", "error_payload", "new_request_id"]

T = TypeVar("T")


def new_request_id() -> str:
    """02：每个响应带 request_id，用于定位问题（也回写 X-Request-Id 响应头）。"""
    return f"req_{uuid.uuid4().hex[:16]}"


def envelope(data: Any, request_id: str) -> Envelope[Any]:
    """成功包装。``data`` 可以是 Pydantic 模型或 dict。"""
    return Envelope[Any](data=data, request_id=request_id)


def error_payload(error: JobError, request_id: str) -> dict[str, Any]:
    """失败包装（由异常处理器产出 JSONResponse）。"""
    return {
        "error": {
            "code": error.code,
            "message": error.message,
            "retryable": error.retryable,
        },
        "request_id": request_id,
    }
