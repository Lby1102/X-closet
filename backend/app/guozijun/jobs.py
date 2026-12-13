"""通用任务存取 + Worker 框架（01 / 02 / 03 的「任务框架」）。

02 的对外契约：
    * ``POST`` 提交耗时任务 → **202 + Job**，前端每 2 秒查 ``GET /jobs/{job_id}``；
    * 提交必须带 ``Idempotency-Key``；同一用户 + 同一路径 + 同一键 + **同一输入**
      复用原任务，输入不同 → **409**；
    * ``Job.status`` 依次为 ``queued / running / succeeded / failed``；成功时
      ``result`` 有值且 ``error=null``，失败时相反；
    * 后台执行失败写入 ``Job.error``，查询该 Job **仍返回 200**。

03 的实现约束：
    * **创建任务、保存幂等键和输入在一个事务完成**；
    * Worker 用**原子状态更新**认领任务；
    * **结果与成功状态一起提交**；
    * **执行超时 300 秒**；
    * ``running`` 超时转 ``failed``；重投时读取已有状态与结果，不重复执行。

三种执行后端（``XCLOSET_JOB_BACKEND``）：
    * ``inline``  —— 提交后在本进程异步执行（单测、单机演示）；
    * ``polling`` —— 落库后由独立 Worker 轮询认领（无 Redis 也能看到 queued→running）；
    * ``celery``  —— Celery + Redis（03 的目标形态，生产用）。

**接入点（给全组）**：各功能负责人只写:

    async def handler(ctx: JobContext) -> dict:
        ctx.set_stage("calling_vision_api")
        ctx.add_warning("趋势查询失败，已跳过")
        return {"image_id": ..., "tags": {...}}

然后 ``jobs.register("garment_analysis", handler)``。刘博远现有的三个处理函数
（``app/liuboyuan/container.py``）用的正是这套 ``ctx.set_stage / add_warning / param``，
可以直接搬过来，不需要改代码。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable, Mapping

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import CODES, ApiError, Conflict, JobNotFound
from app.core.time import now_utc_naive
from app.db.models import IdempotencyRow, JobRow
from app.shared.models import Job, JobError, JobStatus, JobType

__all__ = [
    "Handler",
    "JobContext",
    "JobFailure",
    "JobService",
    "digest_params",
    "new_job_id",
]

logger = logging.getLogger(__name__)


def new_job_id() -> str:
    return f"job_{uuid.uuid4().hex[:12]}"


def digest_params(params: Mapping[str, Any]) -> str:
    """输入摘要：同一幂等键下用它判断「输入是否相同」。

    用 ``sort_keys`` + ``default=str`` 保证同样的输入永远得到同样的摘要
    （与刘博远 ``jobs.py`` 的算法一致，联调时两边判定不会打架）。
    """
    raw = json.dumps(dict(params or {}), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class JobFailure(Exception):
    """处理函数主动失败：三个字段直接写进 ``Job.error``。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


@dataclass
class JobContext:
    """处理函数看到的输入与副作用入口。

    字段与刘博远 ``app/liuboyuan/jobs.py:JobContext`` 保持一致，现有处理函数可以直接
    复用。
    """

    user_id: str
    params: Mapping[str, Any]
    job_id: str
    job_type: str
    runner: "JobService"
    deps: Any = None
    warnings: list[str] = field(default_factory=list)
    success_writer: Callable[[Any], Mapping[str, Any] | None] | None = None

    # ---- 进度 ------------------------------------------------------------ #
    def set_stage(self, stage: str) -> None:
        """写执行步骤（前端轮询时可见）。"""
        self.runner._set_stage(self.job_id, stage)

    def add_warning(self, message: str) -> None:
        """带警告继续（02：``Job.warnings`` 是数组）。"""
        text = str(message or "").strip()
        if text:
            self.warnings.append(text)

    def defer_success(
        self, writer: Callable[[Any], Mapping[str, Any] | None]
    ) -> None:
        """Defer SQL side effects until the result and succeeded state share a transaction."""
        if self.success_writer is not None:
            raise RuntimeError("Job 只能注册一个成功事务写入器")
        self.success_writer = writer

    def checkpoint(self, **values: Any) -> None:
        """Persist provider progress without changing the request's idempotency digest."""
        progress = self.runner._checkpoint(self.job_id, values)
        self.params = {**self.params, "_progress": progress}

    def param(self, name: str, default: Any = None) -> Any:
        return self.params.get(name, default)


Handler = Callable[[JobContext], Awaitable[Mapping[str, Any] | None]]


class JobService:
    """Job 的存取、幂等、认领与执行。"""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        deps: Any = None,
        dispatch: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.timeout = float(settings.job_timeout_seconds)
        self.backend = settings.job_backend
        self.deps = deps
        self._dispatch_hook = dispatch
        self._handlers: dict[str, Handler] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ #
    # 注册
    # ------------------------------------------------------------------ #
    def register(self, job_type: str | JobType, handler: Handler) -> None:
        """注册任务处理函数；同类型重复注册时后者覆盖（联调替换 Mock 用）。"""
        key = job_type.value if isinstance(job_type, JobType) else str(job_type)
        if key not in {item.value for item in JobType}:
            raise ValueError(f"未知任务类型：{key}")
        if key in self._handlers:
            logger.warning("任务类型 %s 被重复注册，后注册的实现生效", key)
        self._handlers[key] = handler

    def registered_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def has_handler(self, job_type: str) -> bool:
        return job_type in self._handlers

    # ------------------------------------------------------------------ #
    # 提交（含幂等）
    # ------------------------------------------------------------------ #
    async def submit(
        self,
        *,
        user_id: str,
        path: str,
        job_type: str | JobType,
        params: Mapping[str, Any] | None = None,
        idempotency_key: str | None,
        session: Session | None = None,
    ) -> Job:
        """在一个事务里创建任务 + 保存幂等键 + 保存输入，然后投递。

        ``session`` 非空时加入调用方事务（不自行提交、也不立即投递）：
        调用方提交后需要调用 :meth:`dispatch_safely` 把排队中的任务交出去。
        这是 ``POST /feedback``「反馈与记忆 Job 同一事务」的接入点。
        """
        user = self._require_text(user_id, "user_id")
        route = self._require_text(path, "path")
        key = self._require_text(idempotency_key, "Idempotency-Key")
        type_value = job_type.value if isinstance(job_type, JobType) else str(job_type)
        if type_value not in {item.value for item in JobType}:
            raise ApiError(f"未知任务类型：{type_value}", code=CODES.INVALID_INPUT)
        if not self.has_handler(type_value):
            raise ApiError(
                f"任务类型尚未实现：{type_value}（该模块负责人还未注册处理函数）",
                code=CODES.INVALID_INPUT,
            )

        payload = dict(params or {})
        digest = digest_params(payload)
        create_kwargs = dict(
            user_id=user,
            path=route,
            key=key,
            job_type=type_value,
            payload=payload,
            digest=digest,
        )
        if session is not None:
            _created, job_id = self._create_or_reuse(session=session, **create_kwargs)
            row = session.get(JobRow, job_id)
            if row is None:  # pragma: no cover - 刚写入的行不应读不到
                raise JobNotFound(f"任务不存在：{job_id}")
            return self._to_job(row)

        created, job_id = self._create_or_reuse(**create_kwargs)
        if created:
            # 投递失败不能把已经提交的任务弄丢：03 要求「投递失败由框架补发 queued 任务」
            self.dispatch_safely(job_id)
        logger.info(
            "任务%s user=%s type=%s job=%s", "创建" if created else "复用",
            user, type_value, job_id,
        )
        return self.get_snapshot(job_id)

    def _create_or_reuse(
        self,
        *,
        user_id: str,
        path: str,
        key: str,
        job_type: str,
        payload: dict[str, Any],
        digest: str,
        session: Session | None = None,
    ) -> tuple[bool, str]:
        if session is not None:
            return self._create_or_reuse_in(
                session,
                user_id=user_id,
                path=path,
                key=key,
                job_type=job_type,
                payload=payload,
                digest=digest,
            )
        try:
            with self.db.session() as active:
                return self._create_or_reuse_in(
                    active,
                    user_id=user_id,
                    path=path,
                    key=key,
                    job_type=job_type,
                    payload=payload,
                    digest=digest,
                )
        except IntegrityError:
            # 并发提交同一幂等键：唯一约束兜底，回读已有任务
            with self.db.session() as active:
                existing = active.scalar(
                    select(IdempotencyRow).where(
                        IdempotencyRow.user_id == user_id,
                        IdempotencyRow.path == path,
                        IdempotencyRow.key == key,
                    )
                )
                if existing is None:
                    raise
                if existing.params_digest != digest:
                    raise Conflict("同一 Idempotency-Key 对应不同输入，拒绝复用原任务")
                return False, existing.job_id

    def _create_or_reuse_in(
        self,
        session: Session,
        *,
        user_id: str,
        path: str,
        key: str,
        job_type: str,
        payload: dict[str, Any],
        digest: str,
    ) -> tuple[bool, str]:
        """在给定会话内做「查幂等键 → 建 Job → 建幂等记录」，不提交。"""
        now = now_utc_naive()
        existing = session.scalar(
            select(IdempotencyRow).where(
                IdempotencyRow.user_id == user_id,
                IdempotencyRow.path == path,
                IdempotencyRow.key == key,
            )
        )
        if existing is not None:
            if existing.params_digest != digest:
                raise Conflict("同一 Idempotency-Key 对应不同输入，拒绝复用原任务")
            return False, existing.job_id

        job_id = new_job_id()
        try:
            # SAVEPOINT：并发插入撞唯一键时只回滚这一段，外层事务仍可继续
            with session.begin_nested():
                session.add(
                    JobRow(
                        job_id=job_id,
                        user_id=user_id,
                        type=job_type,
                        status=JobStatus.queued.value,
                        stage="queued",
                        params=payload,
                        warnings=[],
                        attempts=0,
                        created_at=now,
                        updated_at=now,
                    )
                )
                session.flush()
                session.add(
                    IdempotencyRow(
                        user_id=user_id,
                        path=path,
                        key=key,
                        params_digest=digest,
                        job_id=job_id,
                        created_at=now,
                    )
                )
                session.flush()
        except IntegrityError:
            existing = session.scalar(
                select(IdempotencyRow).where(
                    IdempotencyRow.user_id == user_id,
                    IdempotencyRow.path == path,
                    IdempotencyRow.key == key,
                )
            )
            if existing is None:
                raise
            if existing.params_digest != digest:
                raise Conflict("同一 Idempotency-Key 对应不同输入，拒绝复用原任务")
            return False, existing.job_id
        return True, job_id

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    async def get(self, user_id: str, job_id: str) -> Job:
        """按用户查询任务；不存在或属于他人 → 404。"""
        return self._to_job(self._load_row(user_id, job_id))

    def get_snapshot(self, job_id: str) -> Job:
        """内部用：不校验用户（调用方已经鉴权过）。"""
        with self.db.session() as session:
            row = session.get(JobRow, str(job_id))
            if row is None:  # pragma: no cover - 提交后立即读，不应发生
                raise JobNotFound(f"任务不存在：{job_id}")
            return self._to_job(row)

    def _load_row(self, user_id: str, job_id: str) -> JobRow:
        with self.db.session() as session:
            row = session.scalar(
                select(JobRow).where(
                    JobRow.job_id == str(job_id), JobRow.user_id == str(user_id)
                )
            )
            if row is None:
                session.expunge_all()
                raise JobNotFound(f"任务不存在：{job_id}")
            session.expunge(row)
            return row

    # ------------------------------------------------------------------ #
    # 认领与执行
    # ------------------------------------------------------------------ #
    def claim(self, job_id: str) -> bool:
        """原子认领：只有 ``queued`` 能被改成 ``running``。"""
        now = now_utc_naive()
        with self.db.session() as session:
            result = session.execute(
                update(JobRow)
                .where(JobRow.job_id == str(job_id), JobRow.status == JobStatus.queued.value)
                .values(
                    status=JobStatus.running.value,
                    stage="starting",
                    started_at=now,
                    updated_at=now,
                    attempts=JobRow.attempts + 1,
                )
            )
            return result.rowcount == 1

    def next_queued_id(self) -> str | None:
        with self.db.session() as session:
            return session.scalar(
                select(JobRow.job_id)
                .where(JobRow.status == JobStatus.queued.value)
                .order_by(JobRow.created_at)
                .limit(1)
            )

    async def execute(self, job_id: str) -> Job:
        """认领并执行一个任务；返回结束后的快照。"""
        if not self.claim(job_id):
            # 已被别的 Worker 认领，或已经结束：直接返回现状（不重复执行）
            return self.get_snapshot(job_id)

        with self.db.session() as session:
            row = session.get(JobRow, str(job_id))
            if row is None:  # pragma: no cover
                raise JobNotFound(f"任务不存在：{job_id}")
            session.expunge(row)

        ctx = JobContext(
            user_id=row.user_id,
            params=dict(row.params or {}),
            job_id=row.job_id,
            job_type=row.type,
            runner=self,
            deps=self.deps,
        )
        handler = self._handlers.get(row.type)

        try:
            if handler is None:
                raise JobFailure(
                    CODES.INVALID_INPUT, f"任务类型未注册处理函数：{row.type}"
                )
            result = await asyncio.wait_for(handler(ctx), timeout=self.timeout)
            self._finish_succeeded(
                job_id,
                dict(result or {}),
                ctx.warnings,
                success_writer=ctx.success_writer,
            )
        except asyncio.TimeoutError:
            self._finish_failed(
                job_id,
                JobError(
                    code=CODES.TASK_TIMEOUT,
                    message=f"任务执行超过 {int(self.timeout)} 秒",
                    retryable=True,
                ),
                stage="timeout",
            )
        except asyncio.CancelledError:  # pragma: no cover - 停机
            self._finish_failed(
                job_id,
                JobError(code=CODES.TASK_CANCELLED, message="任务被取消", retryable=True),
                stage="cancelled",
            )
            raise
        except Exception as exc:  # 业务错误与未知异常都收敛成 Job.error
            error = self._to_job_error(exc)
            self._finish_failed(job_id, error, stage="failed")
            logger.info("任务失败 job=%s code=%s msg=%s", job_id, error.code, error.message)
        return self.get_snapshot(job_id)

    def _finish_succeeded(
        self,
        job_id: str,
        result: dict[str, Any],
        warnings: list[str],
        *,
        success_writer: Callable[[Any], Mapping[str, Any] | None] | None = None,
    ) -> None:
        """业务结果（如推荐/搭配）与 Job 成功状态在同一事务提交。"""
        now = now_utc_naive()
        with self.db.session() as session:
            if success_writer is not None:
                persisted_result = success_writer(session)
                if persisted_result is not None:
                    result = dict(persisted_result)
            session.execute(
                update(JobRow)
                .where(JobRow.job_id == str(job_id))
                .values(
                    status=JobStatus.succeeded.value,
                    stage="finished",
                    result=result,
                    error=None,
                    warnings=list(warnings),
                    finished_at=now,
                    updated_at=now,
                )
            )

    def _finish_failed(self, job_id: str, error: JobError, *, stage: str) -> None:
        now = now_utc_naive()
        with self.db.session() as session:
            session.execute(
                update(JobRow)
                .where(JobRow.job_id == str(job_id))
                .values(
                    status=JobStatus.failed.value,
                    stage=stage,
                    result=None,
                    error={
                        "code": error.code,
                        "message": error.message,
                        "retryable": error.retryable,
                    },
                    finished_at=now,
                    updated_at=now,
                )
            )

    def _checkpoint(self, job_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
        with self.db.session() as session:
            row = session.scalar(
                select(JobRow).where(JobRow.job_id == job_id).with_for_update()
            )
            if row is None or row.status != JobStatus.running.value:
                raise RuntimeError("Only a running task can record progress")
            params = dict(row.params or {})
            progress = {**params.get("_progress", {}), **values}
            params["_progress"] = progress
            row.params = params
            row.updated_at = now_utc_naive()
            return progress

    def _set_stage(self, job_id: str, stage: str) -> None:
        """只更新未结束的任务，避免 succeeded 之后又被改。"""
        with self.db.session() as session:
            session.execute(
                update(JobRow)
                .where(
                    JobRow.job_id == str(job_id),
                    JobRow.status.in_([JobStatus.queued.value, JobStatus.running.value]),
                )
                .values(stage=str(stage)[:64], updated_at=now_utc_naive())
            )

    # ------------------------------------------------------------------ #
    # 维护
    # ------------------------------------------------------------------ #
    def sweep_stale(self) -> int:
        """``running`` 超过执行超时 → ``failed``（03：running 超时转 failed）。"""
        cutoff = now_utc_naive() - timedelta(seconds=self.timeout)
        now = now_utc_naive()
        with self.db.session() as session:
            result = session.execute(
                update(JobRow)
                .where(
                    JobRow.status == JobStatus.running.value,
                    JobRow.started_at.is_not(None),
                    JobRow.started_at < cutoff,
                )
                .values(
                    status=JobStatus.failed.value,
                    stage="timeout",
                    result=None,
                    error={
                        "code": CODES.TASK_TIMEOUT,
                        "message": f"任务执行超过 {int(self.timeout)} 秒",
                        "retryable": True,
                    },
                    finished_at=now,
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0)

    def redispatch_queued(
        self, *, older_than_seconds: float = 30.0, limit: int = 50
    ) -> int:
        """补发停在 ``queued`` 的任务（03：投递失败由框架补发）。

        典型场景：Celery broker 抖动导致 `send_task` 失败，任务已经落库但没人消费。
        由运维命令 ``python -m app.guozijun.worker --requeue`` 或定时任务调用。
        ``polling`` 后端不需要（Worker 自己轮询），直接返回 0。
        """
        if self._dispatch_hook is None and self.backend != "celery":
            return 0
        cutoff = now_utc_naive() - timedelta(seconds=older_than_seconds)
        with self.db.session() as session:
            job_ids = list(
                session.scalars(
                    select(JobRow.job_id)
                    .where(
                        JobRow.status == JobStatus.queued.value,
                        JobRow.created_at < cutoff,
                    )
                    .order_by(JobRow.created_at)
                    .limit(limit)
                )
            )
        sent = 0
        for job_id in job_ids:
            if self.dispatch_safely(job_id):
                sent += 1
        return sent

    def dispatch_safely(self, job_id: str) -> bool:
        """投递并吞掉投递层异常；返回是否真的交出去过。

        任务行已经在库里且状态是 ``queued``，投递失败只是「暂时没人消费」，
        交给 :meth:`redispatch_queued` 补发即可，不能让 HTTP 调用方看到 500。
        """
        try:
            return self._dispatch(job_id)
        except Exception as exc:
            logger.warning("任务投递失败，保持 queued 等待补发 job=%s err=%s", job_id, exc)
            return False

    # ------------------------------------------------------------------ #
    # 投递
    # ------------------------------------------------------------------ #
    def _dispatch(self, job_id: str) -> bool:
        """把任务交给执行后端；返回是否发生了投递动作。"""
        if self._dispatch_hook is not None:
            self._dispatch_hook(job_id)
            return True
        if self.backend == "inline":
            task = asyncio.create_task(self._guarded_execute(job_id))
            # 持有引用，避免任务被 GC
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return True
        if self.backend == "celery":
            from app.guozijun.worker import enqueue_job

            enqueue_job(job_id, settings=self.settings)
            return True
        # polling：什么都不做，Worker 轮询时自然认领
        return False

    async def _guarded_execute(self, job_id: str) -> None:
        try:
            await self.execute(job_id)
        except Exception:  # pragma: no cover - 兜底，避免后台任务异常冒到事件循环
            logger.exception("inline 任务异常 job=%s", job_id)

    async def aclose(self) -> None:
        """停止 inline 后端时等待未完成的任务。"""
        pending = [task for task in self._tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # ------------------------------------------------------------------ #
    # 转换
    # ------------------------------------------------------------------ #
    @staticmethod
    def _to_job_error(exc: BaseException) -> JobError:
        """把领域错误收敛成 ``Job.error``。

        按属性识别（``code`` / ``message`` / ``retryable``），因此本项目 ``ApiError``、
        刘博远的 ``ModuleError`` / ``TrendError`` / ``MemoryError`` 都能直接复用。
        """
        code = getattr(exc, "code", None)
        message = getattr(exc, "message", None)
        if isinstance(code, str) and isinstance(message, str):
            return JobError(
                code=code, message=message, retryable=bool(getattr(exc, "retryable", False))
            )
        logger.error("任务发生未处理异常", exc_info=(type(exc), exc, exc.__traceback__))
        return JobError(
            code=CODES.TASK_FAILED, message="任务处理失败，请凭 request_id 查看服务端日志", retryable=False
        )

    @staticmethod
    def _to_job(row: JobRow) -> Job:
        error = None
        if row.error:
            error = JobError(
                code=str(row.error.get("code", CODES.TASK_FAILED)),
                message=str(row.error.get("message", "")),
                retryable=bool(row.error.get("retryable", False)),
            )
        return Job(
            job_id=row.job_id,
            type=JobType(row.type),
            status=JobStatus(row.status),
            stage=row.stage,
            result=row.result,
            error=error,
            warnings=list(row.warnings or []),
        )

    @staticmethod
    def _require_text(value: Any, field: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ApiError(f"缺少 {field}", code=CODES.INVALID_INPUT)
        return text
