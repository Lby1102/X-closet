"""Alembic 环境：数据库 URL 与应用共用一份配置。

    XCLOSET_DATABASE_URL=postgresql+psycopg2://xcloset:xcloset@localhost:5432/xcloset \\
        python -m alembic upgrade head

没设环境变量时用 ``app.core.config.Settings`` 的默认值（开发用的 SQLite 文件）。
"""

from __future__ import annotations

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # 允许在 backend/ 下直接跑 alembic
    sys.path.insert(0, str(ROOT))

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base  # noqa: E402
from app.db import models as _models  # noqa: E402,F401  确保所有表注册到 metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    """命令行 ``-x url=...`` > alembic.ini > 应用配置。"""
    explicit = context.get_x_argument(as_dictionary=True).get("url")
    if explicit:
        return explicit
    configured = config.get_main_option("sqlalchemy.url") or ""
    if configured and not configured.startswith("driver://"):
        return configured
    return get_settings().resolved_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {}) or {}
    configuration["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        configuration, prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=True,  # SQLite 的 ALTER 支持有限，批处理模式更稳
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
