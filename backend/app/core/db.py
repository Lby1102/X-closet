"""数据库会话管理。

开发默认 SQLite（零配置），生产按 03 换 PostgreSQL，只改 ``XCLOSET_DATABASE_URL``。
表结构见 ``app/db/models.py``，迁移由 Alembic 管理（``alembic upgrade head``）。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

__all__ = ["Base", "Database", "metadata"]

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """全部 ORM 表的基类。"""


#: 便于 Alembic 与测试引用
metadata = Base.metadata


def _ensure_sqlite_parent(url: str) -> None:
    """SQLite 文件库的父目录不存在时自动创建。"""
    if not url.startswith("sqlite:///"):
        return
    raw = url[len("sqlite:///") :]
    if not raw or raw.startswith(":memory:"):
        return
    Path(raw).expanduser().parent.mkdir(parents=True, exist_ok=True)


class Database:
    """一个引擎 + 一个 session 工厂；挂在 ``app.state.db`` 上，方便测试隔离。"""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        _ensure_sqlite_parent(url)
        is_sqlite = url.startswith("sqlite")
        connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
        self.url = url
        self.engine: Engine = create_engine(
            url,
            echo=echo,
            future=True,
            pool_pre_ping=not is_sqlite,
            connect_args=connect_args,
        )
        if is_sqlite:
            # SQLite 默认不校验外键，显式打开
            @event.listens_for(self.engine, "connect")
            def _fk_pragma(dbapi_connection, _record):  # pragma: no cover - 驱动回调
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        self.session_factory = sessionmaker(
            bind=self.engine, expire_on_commit=False, future=True
        )

    # ---- 会话 ------------------------------------------------------------ #
    @contextmanager
    def session(self) -> Iterator[Session]:
        """事务型会话：正常提交，异常回滚。"""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def new_session(self) -> Session:
        """手动管理生命周期的会话（Worker 用）。调用方负责 close。"""
        return self.session_factory()

    # ---- 建表 / 销毁 ------------------------------------------------------ #
    def create_all(self) -> None:
        """开发与测试用；生产走 ``alembic upgrade head``。"""
        from app.db import models as _models  # noqa: F401  确保表已注册

        Base.metadata.create_all(self.engine)

    def drop_all(self) -> None:
        from app.db import models as _models  # noqa: F401

        Base.metadata.drop_all(self.engine)

    def dispose(self) -> None:
        self.engine.dispose()
