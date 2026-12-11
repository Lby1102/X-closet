"""错误类型与错误码。

02 的每条错误都是 ``{"code": ..., "message": ..., "retryable": ...}``，HTTP 状态码
单独决定。本文件把「业务错误」和「HTTP 状态码」绑在一起，路由层不需要再判断。
"""

from __future__ import annotations

from typing import Any

from app.shared.models import JobError

__all__ = [
    "CODES",
    "ApiError",
    "Conflict",
    "ImageNotFound",
    "ImageTooLarge",
    "InvalidImage",
    "InvalidInput",
    "JobNotFound",
    "NotFound",
    "PlanConstraintUnsatisfied",
    "TaskTimeout",
    "Unauthorized",
    "UpstreamFailed",
    "WardrobeEmpty",
    "WeatherUnavailable",
]


class CODES:
    """02 / 03 里出现过的错误码，集中在这里，避免各人拼错。"""

    UNAUTHORIZED = "UNAUTHORIZED"
    NOT_FOUND = "NOT_FOUND"
    INVALID_INPUT = "INVALID_INPUT"
    INVALID_IMAGE = "INVALID_IMAGE"
    IMAGE_NOT_FOUND = "IMAGE_NOT_FOUND"
    IMAGE_TOO_LARGE = "IMAGE_TOO_LARGE"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    TASK_TIMEOUT = "TASK_TIMEOUT"
    TASK_FAILED = "TASK_FAILED"
    TASK_CANCELLED = "TASK_CANCELLED"
    UPSTREAM_FAILED = "UPSTREAM_FAILED"
    WEATHER_UNAVAILABLE = "WEATHER_UNAVAILABLE"
    WARDROBE_EMPTY = "WARDROBE_EMPTY"
    NO_VALID_OUTFIT = "NO_VALID_OUTFIT"
    PLAN_CONSTRAINT_UNSATISFIED = "PLAN_CONSTRAINT_UNSATISFIED"
    INVALID_SEASON = "INVALID_SEASON"


class ApiError(Exception):
    """本项目的业务错误基类：自带 02 的 error 结构与 HTTP 状态码。"""

    code: str = CODES.INVALID_INPUT
    status_code: int = 422
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        if retryable is not None:
            self.retryable = retryable

    def to_error(self) -> JobError:
        return JobError(
            code=self.code, message=self.message, retryable=self.retryable
        )

    def to_dict(self) -> dict[str, Any]:
        return self.to_error().model_dump(mode="json")

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"{type(self).__name__}({self.code}, {self.message!r})"


# --------------------------------------------------------------------------- #
# 常用错误
# --------------------------------------------------------------------------- #
class Unauthorized(ApiError):
    """02：缺失或未知 X-User-Id。"""

    code = CODES.UNAUTHORIZED
    status_code = 401


class NotFound(ApiError):
    """02：资源在当前用户下不存在。"""

    code = CODES.NOT_FOUND
    status_code = 404


class InvalidInput(ApiError):
    """02：字段或业务条件无效。"""

    code = CODES.INVALID_INPUT
    status_code = 422


class Conflict(ApiError):
    """02：幂等键冲突。"""

    code = CODES.IDEMPOTENCY_CONFLICT
    status_code = 409


class ImageNotFound(NotFound):
    code = CODES.IMAGE_NOT_FOUND


class InvalidImage(ApiError):
    """02：图片无法解码。"""

    code = CODES.INVALID_IMAGE
    status_code = 422


class ImageTooLarge(ApiError):
    """02：超过 10 MB。"""

    code = CODES.IMAGE_TOO_LARGE
    status_code = 413


class JobNotFound(NotFound):
    code = CODES.JOB_NOT_FOUND


class UpstreamFailed(ApiError):
    """02 / 03：外部服务失败或超时，可重试。"""

    code = CODES.UPSTREAM_FAILED
    status_code = 502
    retryable = True


class TaskTimeout(ApiError):
    code = CODES.TASK_TIMEOUT
    status_code = 504
    retryable = True


class WeatherUnavailable(ApiError):
    """03：天气失败按天气错误终止本任务。"""

    code = CODES.WEATHER_UNAVAILABLE
    status_code = 502
    retryable = True


class WardrobeEmpty(ApiError):
    """03：衣橱为空。"""

    code = CODES.WARDROBE_EMPTY
    status_code = 422


class PlanConstraintUnsatisfied(ApiError):
    """03：多日规划在限制条件下无解。"""

    code = CODES.PLAN_CONSTRAINT_UNSATISFIED
    status_code = 422
