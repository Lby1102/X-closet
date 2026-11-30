"""FastAPI 依赖：配置、数据库会话、当前用户、request_id。

全部从 ``request.app.state`` 取，因此每个 ``create_app()`` 实例互不干扰，测试可以
并行起多个 app（不同 SQLite 文件）。
"""

from __future__ import annotations

from typing import Iterator

from fastapi import Header, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import Unauthorized

__all__ = [
    "get_current_user",
    "get_database",
    "get_images",
    "get_jobs",
    "get_request_id",
    "get_services",
    "get_settings_from_app",
    "session_dependency",
]


def get_settings_from_app(request: Request) -> Settings:
    return request.app.state.settings


def get_database(request: Request) -> Database:
    return request.app.state.db


def get_services(request: Request):
    """一次装配的全部服务（``app.state.services``）。"""
    return request.app.state.services


def get_images(request: Request):
    return request.app.state.services.images


def get_jobs(request: Request):
    return request.app.state.services.jobs


def get_request_id(request: Request) -> str:
    """由中间件写入；缺省时兜底生成一个，保证响应结构永远成立。"""
    return getattr(request.state, "request_id", "") or request.headers.get(
        "X-Request-Id", ""
    )


def session_dependency(request: Request) -> Iterator[Session]:
    """每个请求一个会话（FastAPI 在响应结束后关闭）。"""
    db: Database = request.app.state.db
    session = db.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_current_user(
    request: Request,
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> str:
    """02：课程演示用 ``X-User-Id`` 指定预置用户，缺失或未知返回 401。"""
    user = (x_user_id or "").strip()
    if not user:
        raise Unauthorized("缺少 X-User-Id")
    whitelist = request.app.state.settings.user_whitelist
    if whitelist and user not in whitelist:
        raise Unauthorized(f"未知用户：{user}")
    return user
