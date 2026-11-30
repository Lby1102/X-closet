"""Worker：把 ``queued`` 任务真正跑起来。

三种后端（与 ``JobService`` 一致）：
    * ``inline``  —— 由 Web 进程自己的事件循环执行，不启 Worker；
    * ``polling`` —— 本文件的轮询 Worker，``queued → running → 结束``全在数据库里可见；
    * ``celery``  —— ``celery -A app.guozijun.worker worker``（Redis 作 broker，03 的目标形态）。

为什么默认 ``polling``：03 要求 PostgreSQL 保存任务状态、Redis 只做队列。课程环境不一定
随时有 Redis，轮询 Worker 用同一套「原子认领 + 状态机」就能演示 queued/running/超时，
换成 Celery 时业务 handler 一行都不改。

启动：
    python -m app.guozijun.worker --once     # 跑完当前队列就退出（联调/演示）
    python -m app.guozijun.worker --loop     # 常驻
    python -m app.guozijun.worker --sweep    # 只做一次 running 超时清理
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from typing import Any

from app.core.config import Settings, get_settings
from app.core.db import Database
from app.core.time import now_utc_naive

__all__ = [
    "WorkerLoop",
    "build_worker_service",
    "enqueue_job",
    "get_celery",
    "main",
    "run_job_task",
    "run_polling_forever",
    "run_polling_once",
]

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 装配
# --------------------------------------------------------------------------- #
def build_worker_service(settings: Settings | None = None):
    """独立进程里的服务装配（Worker / Celery 任务用）。"""
    from app.guozijun.bootstrap import build_services

    return build_services(settings or get_settings(), start_worker=False)


def run_polling_once(service: Any, *, limit: int = 100) -> int:
    """把当前队列里能跑的任务跑完（同步包装，便于 CLI 与 Celery 复用）。"""

    async def _drain() -> int:
        done = 0
        for _ in range(limit):
            job_id = service.jobs.next_queued_id()
            if job_id is None:
                break
            await service.jobs.execute(job_id)
            done += 1
        return done

    return asyncio.run(_drain())


def run_polling_forever(service: Any, settings: Settings, stop_event: Any = None) -> int:
    """常驻轮询：认领 → 执行 → 清理超时。"""

    async def _loop() -> int:
        processed = 0
        last_sweep = 0.0
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            job_id = service.jobs.next_queued_id()
            if job_id is None:
                await asyncio.sleep(max(0.05, settings.job_poll_interval))
            else:
                try:
                    await service.jobs.execute(job_id)
                    processed += 1
                except Exception:  # pragma: no cover - Worker 不因单任务崩掉
                    logger.exception("Worker 执行任务失败 job=%s", job_id)
            now = time.monotonic()
            if now - last_sweep >= 30.0:
                last_sweep = now
                swept = service.jobs.sweep_stale()
                if swept:
                    logger.warning("清理超时任务 %s 个", swept)
        return processed

    return asyncio.run(_loop())


class WorkerLoop:
    """在 Web 进程里跑一个后台轮询协程（``XCLOSET_JOB_BACKEND=polling`` 时启用）。"""

    def __init__(self, service: Any, settings: Settings) -> None:
        self.service = service
        self.settings = settings
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def _run(self) -> None:
        last_sweep = 0.0
        while not self._stop.is_set():
            job_id = self.service.jobs.next_queued_id()
            if job_id is None:
                await asyncio.sleep(max(0.05, self.settings.job_poll_interval))
            else:
                try:
                    await self.service.jobs.execute(job_id)
                except Exception:  # pragma: no cover
                    logger.exception("后台 Worker 执行失败 job=%s", job_id)
            now = time.monotonic()
            if now - last_sweep >= 30.0:
                last_sweep = now
                self.service.jobs.sweep_stale()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.get_event_loop().create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None


# --------------------------------------------------------------------------- #
# Celery（03 的目标形态）
# --------------------------------------------------------------------------- #
_celery: Any = None


def get_celery(settings: Settings | None = None):
    """惰性构造 Celery 应用（未安装 celery 时给出明确错误）。"""
    global _celery
    if _celery is not None:
        return _celery
    try:
        from celery import Celery
    except ImportError as exc:  # pragma: no cover - 未装 celery
        raise RuntimeError(
            "未安装 celery；请 pip install -r requirements.txt，"
            "或改用 XCLOSET_JOB_BACKEND=polling"
        ) from exc

    conf = settings or get_settings()
    app = Celery(
        "xcloset",
        broker=conf.celery_broker_url,
        backend=conf.celery_result_backend,
    )
    app.conf.update(
        task_default_queue="xcloset",
        task_acks_late=True,          # 消费完再 ack，Worker 崩了能重投
        worker_prefetch_multiplier=1,  # 一次只拿一个，长任务不被别的 Worker 空转
        broker_connection_retry_on_startup=True,
        timezone="Asia/Shanghai",
    )
    app.task(name="xcloset.run_job", bind=False)(run_job_task)
    _celery = app
    return app


def enqueue_job(job_id: str, settings: Settings | None = None) -> None:
    """把任务投进 Redis 队列。"""
    get_celery(settings).send_task("xcloset.run_job", args=[job_id], queue="xcloset")


def run_job_task(job_id: str) -> str:
    """Celery 任务体：同步入口里跑一次异步执行。

    Windows 上 Celery 的 prefork 不可用，必须 ``--pool=solo``（README 有说明）。
    """
    service = build_worker_service()
    job = asyncio.run(service.jobs.execute(job_id))
    return f"{job.job_id}:{job.status.value}"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X Closet Worker（郭子骏：任务框架）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="跑完当前队列就退出")
    group.add_argument("--loop", action="store_true", help="常驻轮询")
    group.add_argument("--sweep", action="store_true", help="只清理 running 超时任务")
    group.add_argument(
        "--requeue", action="store_true", help="补发停在 queued 的任务（celery 投递失败时）"
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )
    settings = get_settings()
    os.environ.setdefault("XCLOSET_JOB_BACKEND", settings.job_backend)
    service = build_worker_service(settings)

    if args.sweep:
        count = service.jobs.sweep_stale()
        print(f"清理超时任务 {count} 个", flush=True)
        return 0

    if args.requeue:
        count = service.jobs.redispatch_queued(older_than_seconds=0)
        print(f"补发任务 {count} 个", flush=True)
        return 0

    if args.loop:
        print("Worker 常驻启动（Ctrl+C 退出）", flush=True)
        try:
            processed = run_polling_forever(service, settings)
        except KeyboardInterrupt:  # pragma: no cover - 手工停止
            processed = -1
        print(f"处理任务 {processed} 个", flush=True)
        return 0

    processed = run_polling_once(service, limit=args.limit)
    print(f"处理任务 {processed} 个（{now_utc_naive().isoformat()}）", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
