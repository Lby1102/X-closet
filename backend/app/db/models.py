"""SQLAlchemy 表定义（03「接口与业务数据」）。

设计要点：
    * 业务记录与任务状态都进数据库（SQLite 开发 / PostgreSQL 生产）；
    * 任务表只由任务框架写，业务表由各模块的 repository 写，谁的表谁负责；
    * 结构变更统一走 Alembic，迁移文件由郭子骏合入（01 文档）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import now_utc_naive

GARMENT_VECTOR_DIM = 512

__all__ = [
    "FeedbackRow",
    "GarmentRow",
    "IdempotencyRow",
    "ImageRow",
    "InspirationRow",
    "JobRow",
    "OutfitRow",
    "PlanRow",
    "ProfileRow",
    "RecommendationRow",
    "UserRow",
]


# --------------------------------------------------------------------------- #
# 用户
# --------------------------------------------------------------------------- #
class UserRow(Base):
    """课程演示的预置用户；``X-User-Id`` 白名单也读这张表（可选）。"""

    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


# --------------------------------------------------------------------------- #
# 图片（上传模块）
# --------------------------------------------------------------------------- #
class ImageRow(Base):
    """02：``image_id`` / 所属用户 / 存储位置。

    ``storage_key`` 指向对象存储里的对象名（本地实现就是磁盘相对路径），
    ``image_url`` 是对外可访问地址（``/media/...``）。
    """

    __tablename__ = "images"

    image_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    image_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    media_type: Mapped[str] = mapped_column(String(64), default="image/jpeg")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


# --------------------------------------------------------------------------- #
# 衣橱（刘博远的业务表，结构由我定义）
# --------------------------------------------------------------------------- #
class GarmentRow(Base):
    """02：列表只返回用户已确认入库的单品。"""

    __tablename__ = "garments"

    garment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    image_id: Mapped[str] = mapped_column(String(64), nullable=False)
    image_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    # 02 · Tags 的完整字段快照；查询/筛选按 JSON 读取，避免过早拆表
    tags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc_naive, onupdate=now_utc_naive
    )


class GarmentVectorRow(Base):
    """已确认衣物的向量；独立 Worker 与 API 使用同一份索引。"""

    __tablename__ = "garment_vectors"
    __table_args__ = (Index("ix_garment_vectors_lookup", "user_id", "model", "category"),)

    garment_id: Mapped[str] = mapped_column(
        ForeignKey("garments.garment_id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding: Mapped[Any] = mapped_column(
        Vector(GARMENT_VECTOR_DIM).with_variant(JSON(), "sqlite"), nullable=False
    )


class TrendCaseRow(Base):
    """Collected trend cases shared by task execution and recommendation."""

    __tablename__ = "trend_cases"
    __table_args__ = (
        UniqueConstraint("user_id", "source_key", name="uq_trend_case_source"),
        Index("ix_trend_cases_lookup", "user_id", "scene", "season"),
    )

    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_key: Mapped[str] = mapped_column(String(64), nullable=False)
    scene: Mapped[str | None] = mapped_column(String(32), nullable=True)
    season: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    embedding: Mapped[Any | None] = mapped_column(
        Vector(GARMENT_VECTOR_DIM).with_variant(JSON(), "sqlite"), nullable=True
    )
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class InspirationRow(Base):
    """02：个人喜好图片，推荐时读取最近三张。"""

    __tablename__ = "inspirations"

    inspiration_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    image_id: Mapped[str] = mapped_column(String(64), nullable=False)
    image_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


# --------------------------------------------------------------------------- #
# 搭配 / 推荐
# --------------------------------------------------------------------------- #
class OutfitRow(Base):
    """02 · Outfit：一套搭配（单品 ID 列表 + 理由）。"""

    __tablename__ = "outfits"

    outfit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    garment_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class RecommendationRow(Base):
    """02 · Recommendation：推荐结果 + 使用的天气快照（03 要求随结果存）。"""

    __tablename__ = "recommendations"

    recommendation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    outfit_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    weather_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class FeedbackRow(Base):
    """02 / 03：反馈记录，供 ``memory.update`` 读取；``feedback_id`` 唯一去重。

    02 要求「反馈提交也携带 Idempotency-Key」，因此同一用户的同一键只入库一次
    （``uq_feedback_user_key``）。SQLite 把 NULL 视为互不相同，无键的历史数据不受影响。
    """

    __tablename__ = "feedbacks"

    feedback_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    outfit_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("outfits.outfit_id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    style_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)

    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_feedback_user_key"),
    )


class ProfileRow(Base):
    """03 · Profile 的持久化形态：显式偏好 + 学习权重 + 版本。"""

    __tablename__ = "profiles"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    explicit: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    learned_weights: Mapped[dict[str, float]] = mapped_column(JSON, default=dict)
    applied_feedback_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc_naive, onupdate=now_utc_naive
    )


# --------------------------------------------------------------------------- #
# 任务框架
# --------------------------------------------------------------------------- #
class JobRow(Base):
    """02 · Job 的持久化形态（03：创建任务、保存幂等键和输入在一个事务完成）。"""

    __tablename__ = "jobs"

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(64), default="queued")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # 外部生成已受理时保存供应商任务号，复用查询、防重复生成（03）
    provider_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc_naive, onupdate=now_utc_naive
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_jobs_status_created", "status", "created_at"),
    )


class IdempotencyRow(Base):
    """02：同一用户 + 同一路径 + 同一键 + 同一输入 → 复用原任务；输入不同 409。"""

    __tablename__ = "idempotency_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(String(128), nullable=False)
    key: Mapped[str] = mapped_column(String(256), nullable=False)
    params_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)

    __table_args__ = (
        UniqueConstraint("user_id", "path", "key", name="uq_idempotency_user_path_key"),
    )


# --------------------------------------------------------------------------- #
# 多日规划
# --------------------------------------------------------------------------- #
class PlanRow(Base):
    """02 · Plan：每日搭配 + 打包单品 ID 列表。"""

    __tablename__ = "plans"

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    city: Mapped[str] = mapped_column(String(128), default="")
    days: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    packing_garment_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
