from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from app.schemas import Job, JobError, JobStatus


class IdempotencyConflict(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


class JobStore:
    """Small durable queue shared by the API and independent polling Worker.

    ``XCLOSET_TASK_DB`` may point at a local SQLite file. The shared backend can
    replace this store with its PostgreSQL JobService without changing processors.
    """

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.getenv("XCLOSET_TASK_DB", "runtime/tasks.sqlite3")
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        if self.path != ":memory:":
            db.execute("PRAGMA journal_mode=WAL")
        try:
            yield db
        finally:
            db.close()

    def initialize(self) -> None:
        with self._connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, path TEXT NOT NULL,
                    type TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL,
                    params TEXT NOT NULL, result TEXT, error TEXT, warnings TEXT NOT NULL,
                    request_id TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_jobs_status_created ON jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS idempotency (
                    user_id TEXT NOT NULL, path TEXT NOT NULL, key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY(user_id, path, key)
                );
                CREATE TABLE IF NOT EXISTS saved_resources (
                    user_id TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL,
                    payload TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, resource_type, resource_id)
                );
                """
            )

    def enqueue(self, *, user_id: str, path: str, job_type: str,
                params: Mapping[str, Any], key: str, request_id: str) -> tuple[Job, bool]:
        payload = dict(params)
        fingerprint = _fingerprint(payload)
        now = _now()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT fingerprint, job_id FROM idempotency WHERE user_id=? AND path=? AND key=?",
                (user_id, path, key),
            ).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    db.rollback()
                    raise IdempotencyConflict("相同 Idempotency-Key 已用于不同请求内容。")
                row = db.execute("SELECT * FROM jobs WHERE job_id=?", (old["job_id"],)).fetchone()
                db.commit()
                return self._to_job(row), False

            from uuid import uuid4
            job_id = f"job_{uuid4().hex[:12]}"
            db.execute(
                "INSERT INTO jobs(job_id,user_id,path,type,status,stage,params,result,error,warnings,request_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, user_id, path, job_type, "queued", "queued", _json(payload), None,
                 None, "[]", request_id, now, now),
            )
            db.execute("INSERT INTO idempotency(user_id,path,key,fingerprint,job_id) VALUES(?,?,?,?,?)",
                       (user_id, path, key, fingerprint, job_id))
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            db.commit()
            return self._to_job(row), True

    def claim_next(self) -> dict[str, Any] | None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
            if row is None:
                db.commit()
                return None
            updated = db.execute(
                "UPDATE jobs SET status='running',stage='starting',updated_at=? WHERE job_id=? AND status='queued'",
                (_now(), row["job_id"]),
            ).rowcount
            if not updated:
                db.rollback()
                return None
            claimed = dict(db.execute("SELECT * FROM jobs WHERE job_id=?", (row["job_id"],)).fetchone())
            db.commit()
            claimed["params"] = json.loads(claimed["params"])
            return claimed

    def stage(self, job_id: str, stage: str) -> None:
        with self._connection() as db:
            db.execute("UPDATE jobs SET stage=?,updated_at=? WHERE job_id=? AND status='running'",
                       (stage, _now(), job_id))

    def succeed(self, job_id: str, *, result: Mapping[str, Any], warnings: list[str],
                resource: tuple[str, str, Mapping[str, Any]] | None = None,
                additional_resources: list[tuple[str, str, Mapping[str, Any]]] | None = None) -> None:
        now = _now()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,user_id FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None or row["status"] != "running":
                db.rollback()
                return
            for kind, resource_id, payload in ([resource] if resource is not None else []) + (additional_resources or []):
                db.execute(
                    "INSERT OR IGNORE INTO saved_resources(user_id,resource_type,resource_id,payload,created_at) VALUES(?,?,?,?,?)",
                    (row["user_id"], kind, resource_id, _json(payload), now),
                )
            db.execute("UPDATE jobs SET status='succeeded',stage='completed',result=?,error=NULL,warnings=?,updated_at=? WHERE job_id=?",
                       (_json(dict(result)), _json(warnings), now, job_id))
            db.commit()

    def fail(self, job_id: str, *, code: str, message: str, retryable: bool = False,
             warnings: list[str] | None = None) -> None:
        with self._connection() as db:
            db.execute("UPDATE jobs SET status='failed',stage='failed',result=NULL,error=?,warnings=?,updated_at=? WHERE job_id=? AND status='running'",
                       (_json({"code": code, "message": message, "retryable": retryable}),
                        _json(warnings or []), _now(), job_id))

    def fail_stale(self, timeout_seconds: int = 300) -> int:
        """Mark abandoned running jobs failed after the contract timeout."""
        with self._connection() as db:
            rows = db.execute(
                "SELECT job_id FROM jobs WHERE status='running' "
                "AND (julianday('now') - julianday(updated_at)) * 86400 > ?",
                (timeout_seconds,),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE jobs SET status='failed',stage='failed',result=NULL,"
                    "error=?,updated_at=? WHERE job_id=? AND status='running'",
                    (_json({"code": "TASK_TIMEOUT", "message": "Worker 中断，任务超过时限。", "retryable": True}),
                     _now(), row["job_id"]),
                )
            return len(rows)

    def get(self, user_id: str, job_id: str) -> Job | None:
        with self._connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE user_id=? AND job_id=?", (user_id, job_id)).fetchone()
            return self._to_job(row) if row else None

    def get_resource(self, user_id: str, resource_type: str, resource_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute("SELECT payload FROM saved_resources WHERE user_id=? AND resource_type=? AND resource_id=?",
                              (user_id, resource_type, resource_id)).fetchone()
            return json.loads(row["payload"]) if row else None

    @staticmethod
    def _to_job(row: sqlite3.Row | dict[str, Any]) -> Job:
        return Job(job_id=row["job_id"], type=row["type"], status=JobStatus(row["status"]),
                   stage=row["stage"], result=json.loads(row["result"]) if row["result"] else None,
                   error=JobError.model_validate_json(row["error"]) if row["error"] else None,
                   warnings=json.loads(row["warnings"]), request_id=row["request_id"])
