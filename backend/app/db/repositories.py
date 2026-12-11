"""业务表的读写（数据库接入点）。

这些函数是**各模块写自己 repository 的参考实现**：表结构由我定义，读写留在各自模块。
骨架阶段被契约占位端点复用，保证「上传 → 识别 → 入库 → 推荐 → 规划」一条链路能跑通。

字段与 02 一一对应，返回值一律是 ``app.shared.models`` 的共享模型，调用方不需要
知道表长什么样。
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import Database
from app.core.time import now_utc_naive
from app.db.models import (
    FeedbackRow,
    GarmentRow,
    InspirationRow,
    OutfitRow,
    ProfileRow,
    RecommendationRow,
)
from app.shared.models import (
    FeedbackCreated,
    Garment,
    Inspiration,
    Outfit,
    Preferences,
    Recommendation,
    Tags,
)

__all__ = [
    "create_feedback",
    "create_garment",
    "create_inspiration",
    "get_outfit",
    "get_preferences",
    "get_recommendation",
    "bump_profile_version",
    "list_garments",
    "list_inspirations",
    "put_preferences",
    "save_recommendation",
    "update_garment_tags",
]


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@contextmanager
def _scope(db: Database, session: Session | None = None) -> Iterator[Session]:
    """复用调用方事务：传入 ``session`` 时不自开会话、也不提交，由调用方统一提交。

    ``POST /feedback`` 要求「反馈与记忆 Job 同一事务」，因此这里必须能把读写挂在
    同一个 ``Session`` 上；不传 ``session`` 时保持原有「自开自提交」语义。
    """
    if session is not None:
        yield session
        return
    with db.session() as owned:
        yield owned


# --------------------------------------------------------------------------- #
# 衣橱
# --------------------------------------------------------------------------- #
def _garment_model(row: GarmentRow) -> Garment:
    return Garment(
        garment_id=row.garment_id,
        image_id=row.image_id,
        image_url=row.image_url,
        tags=Tags(**(row.tags or {})),
    )


def list_garments(
    db: Database, user_id: str, category: str | None = None
) -> list[Garment]:
    with db.session() as session:
        rows = session.scalars(
            select(GarmentRow)
            .where(GarmentRow.user_id == str(user_id))
            .order_by(GarmentRow.created_at)
        ).all()
        items = [_garment_model(row) for row in rows]
    if category:
        items = [item for item in items if item.tags.category.value == category]
    return items


def get_garment(
    db: Database, user_id: str, garment_id: str, *, session: Session | None = None
) -> Garment | None:
    with _scope(db, session) as active:
        row = active.scalar(
            select(GarmentRow).where(
                GarmentRow.garment_id == str(garment_id),
                GarmentRow.user_id == str(user_id),
            )
        )
        return _garment_model(row) if row is not None else None


def create_garment(
    db: Database,
    user_id: str,
    image_id: str,
    image_url: str,
    tags: Tags,
    *,
    garment_id: str | None = None,
) -> Garment:
    now = now_utc_naive()
    # 允许上层（刘博远的 WardrobeService）决定 ID：他先生成再写库，避免两套 ID 规则
    new_garment_id = str(garment_id or new_id("gar"))
    with db.session() as session:
        session.add(
            GarmentRow(
                garment_id=new_garment_id,
                user_id=str(user_id),
                image_id=str(image_id),
                image_url=str(image_url),
                tags=tags.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
            )
        )
    return Garment(
        garment_id=new_garment_id, image_id=image_id, image_url=image_url, tags=tags
    )


def update_garment_tags(
    db: Database, user_id: str, garment_id: str, tags: Tags
) -> Garment | None:
    with db.session() as session:
        row = session.scalar(
            select(GarmentRow).where(
                GarmentRow.garment_id == str(garment_id),
                GarmentRow.user_id == str(user_id),
            )
        )
        if row is None:
            return None
        row.tags = tags.model_dump(mode="json")
        row.updated_at = now_utc_naive()
        return _garment_model(row)


def count_garments(db: Database, user_id: str) -> int:
    with db.session() as session:
        rows = session.scalars(
            select(GarmentRow).where(GarmentRow.user_id == str(user_id))
        ).all()
        return len(rows)


# --------------------------------------------------------------------------- #
# 偏好 / 画像
# --------------------------------------------------------------------------- #
def get_preferences(db: Database, user_id: str) -> Preferences:
    with db.session() as session:
        row = session.get(ProfileRow, str(user_id))
        if row is None:
            return Preferences()
        return Preferences(**(row.explicit or {}))


def put_preferences(
    db: Database, user_id: str, liked_styles: Iterable[str], avoid_tags: Iterable[str]
) -> Preferences:
    payload = Preferences(
        liked_styles=list(liked_styles or []), avoid_tags=list(avoid_tags or [])
    )
    now = now_utc_naive()
    with db.session() as session:
        row = session.get(ProfileRow, str(user_id))
        if row is None:
            session.add(
                ProfileRow(
                    user_id=str(user_id),
                    version=0,
                    explicit=payload.model_dump(mode="json"),
                    learned_weights={},
                    applied_feedback_ids=[],
                    updated_at=now,
                )
            )
        else:
            row.explicit = payload.model_dump(mode="json")
            row.updated_at = now
    return payload


def bump_profile_version(db: Database, user_id: str) -> int:
    """偏好记忆更新的占位实现：事务内递增版本（03：事务递增 version 后成功）。"""
    with db.session() as session:
        row = session.get(ProfileRow, str(user_id))
        if row is None:
            row = ProfileRow(
                user_id=str(user_id),
                version=1,
                explicit={},
                learned_weights={},
                applied_feedback_ids=[],
                updated_at=now_utc_naive(),
            )
            session.add(row)
        else:
            row.version = int(row.version or 0) + 1
            row.updated_at = now_utc_naive()
        return int(row.version)


# --------------------------------------------------------------------------- #
# 喜好图
# --------------------------------------------------------------------------- #
def create_inspiration(
    db: Database,
    user_id: str,
    *,
    image_id: str,
    image_url: str,
    tags: Iterable[str] | None = None,
    source_url: str | None = None,
    created_at: datetime | None = None,
) -> Inspiration:
    now = created_at or now_utc_naive()
    inspiration_id = new_id("insp")
    payload = [str(item) for item in (tags or [])]
    with db.session() as session:
        session.add(
            InspirationRow(
                inspiration_id=inspiration_id,
                user_id=str(user_id),
                image_id=str(image_id),
                image_url=str(image_url),
                tags=payload,
                source_url=source_url,
                created_at=now,
            )
        )
    return Inspiration(
        inspiration_id=inspiration_id,
        image_id=str(image_id),
        image_url=str(image_url),
        tags=payload,
        source_url=source_url,
    )


def list_inspirations(db: Database, user_id: str) -> list[Inspiration]:
    with db.session() as session:
        rows = session.scalars(
            select(InspirationRow)
            .where(InspirationRow.user_id == str(user_id))
            .order_by(InspirationRow.created_at.desc())
        ).all()
        return [
            Inspiration(
                inspiration_id=row.inspiration_id,
                image_id=row.image_id,
                image_url=row.image_url,
                tags=list(row.tags or []),
                source_url=row.source_url,
            )
            for row in rows
        ]


# --------------------------------------------------------------------------- #
# 搭配 / 推荐
# --------------------------------------------------------------------------- #
def save_recommendation(
    db: Database,
    user_id: str,
    outfits: list[tuple[list[str], str]],
    *,
    warnings: list[str] | None = None,
    weather_snapshot: dict[str, Any] | None = None,
) -> Recommendation:
    """把若干套搭配落库并返回 02 的 ``Recommendation``。"""
    with db.session() as session:
        return save_recommendation_in_session(
            session,
            user_id,
            outfits,
            warnings=warnings,
            weather_snapshot=weather_snapshot,
        )


def save_recommendation_in_session(
    session: Session,
    user_id: str,
    outfits: list[tuple[list[str], str]],
    *,
    warnings: list[str] | None = None,
    weather_snapshot: dict[str, Any] | None = None,
) -> Recommendation:
    """在调用方事务中保存推荐与搭配，供 Job 结果原子提交使用。"""
    now = now_utc_naive()
    recommendation_id = new_id("rec")
    saved: list[Outfit] = []
    with db.session() as session:
        for garment_ids, reason in outfits:
            outfit_id = new_id("outfit")
            session.add(
                OutfitRow(
                    outfit_id=outfit_id,
                    user_id=str(user_id),
                    garment_ids=list(garment_ids),
                    reason=reason,
                    created_at=now,
                )
            )
            saved.append(
                Outfit(outfit_id=outfit_id, garment_ids=list(garment_ids), reason=reason)
            )
        session.add(
            RecommendationRow(
                recommendation_id=recommendation_id,
                user_id=str(user_id),
                outfit_ids=[item.outfit_id for item in saved],
                warnings=list(warnings or []),
                weather_snapshot=weather_snapshot,
                created_at=now,
            )
        )
    return Recommendation(
        recommendation_id=recommendation_id,
        outfits=saved,
        warnings=list(warnings or []),
    )


def get_recommendation(
    db: Database, user_id: str, recommendation_id: str
) -> Recommendation | None:
    with db.session() as session:
        row = session.scalar(
            select(RecommendationRow).where(
                RecommendationRow.recommendation_id == str(recommendation_id),
                RecommendationRow.user_id == str(user_id),
            )
        )
        if row is None:
            return None
        outfit_ids = list(row.outfit_ids or [])
        warnings = list(row.warnings or [])
        outfits: list[Outfit] = []
        for outfit_id in outfit_ids:
            outfit_row = session.get(OutfitRow, outfit_id)
            if outfit_row is None:
                continue
            outfits.append(
                Outfit(
                    outfit_id=outfit_row.outfit_id,
                    garment_ids=list(outfit_row.garment_ids or []),
                    reason=outfit_row.reason or "",
                )
            )
        return Recommendation(
            recommendation_id=row.recommendation_id, outfits=outfits, warnings=warnings
        )


def get_outfit(
    db: Database, user_id: str, outfit_id: str, *, session: Session | None = None
) -> Outfit | None:
    with _scope(db, session) as active:
        row = active.scalar(
            select(OutfitRow).where(
                OutfitRow.outfit_id == str(outfit_id), OutfitRow.user_id == str(user_id)
            )
        )
        if row is None:
            return None
        return Outfit(
            outfit_id=row.outfit_id,
            garment_ids=list(row.garment_ids or []),
            reason=row.reason or "",
        )


# --------------------------------------------------------------------------- #
# 反馈
# --------------------------------------------------------------------------- #
def create_feedback(
    db: Database,
    user_id: str,
    *,
    outfit_id: str,
    action: str,
    reason: str | None = None,
    style_tags: Iterable[str] | None = None,
    idempotency_key: str | None = None,
    session: Session | None = None,
) -> FeedbackCreated:
    now = now_utc_naive()
    key = (idempotency_key or "").strip() or None
    with _scope(db, session) as active:
        if key is not None:
            # 02：同一用户同一幂等键只入库一次
            existing = active.scalar(
                select(FeedbackRow).where(
                    FeedbackRow.user_id == str(user_id),
                    FeedbackRow.idempotency_key == key,
                )
            )
            if existing is not None:
                return FeedbackCreated(
                    feedback_id=existing.feedback_id, memory_job_id=""
                )
        feedback_id = new_id("fb")
        active.add(
            FeedbackRow(
                feedback_id=feedback_id,
                user_id=str(user_id),
                outfit_id=str(outfit_id),
                action=str(action),
                reason=reason,
                style_tags=[str(item) for item in (style_tags or [])],
                idempotency_key=key,
                created_at=now,
            )
        )
    return FeedbackCreated(feedback_id=feedback_id, memory_job_id="")
