"""把 SQL 表接成刘博远模块（``app.liuboyuan``）定义好的端口。

03 的约定是「谁的表谁负责、读写留在各自模块」，但**数据源只有一份**：
这里的实现全部转调 ``app.db.repositories``（或直接读同一张表），因此
HTTP 端点、推荐编排、复核、多日规划看到的都是同一批行。

失败语义与对方的 Mock 保持一致：
    * 别人的 ``garment_id`` 查不到（按 user_id 过滤），不会跨用户泄露；
    * ``ProfileStore.commit`` 用版本 CAS，冲突抛 ``StoreConflict``。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.db import Database
from app.core.time import now_utc_naive
from app.db import repositories as repo
from app.db.models import FeedbackRow, InspirationRow, ProfileRow
from app.shared.models import Garment as SharedGarment
from app.shared.models import Preferences as SharedPreferences
from app.shared.models import Tags as SharedTags

__all__ = [
    "SqlFeedbackSource",
    "SqlGarmentRepository",
    "SqlInspirationsAdapter",
    "SqlPreferencesSource",
    "SqlProfileStore",
]

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 类型转换
# --------------------------------------------------------------------------- #
def _shared_tags(tags: Any) -> SharedTags:
    """接受共享 Tags、对方的 Tags 模型或 dict，统一成共享模型再落库。"""
    if isinstance(tags, SharedTags):
        return tags
    dump = getattr(tags, "model_dump", None)
    if callable(dump):
        return SharedTags(**dump())
    if isinstance(tags, dict):
        return SharedTags(**tags)
    raise TypeError(f"无法识别的标签类型：{type(tags)!r}")


def _category_value(category: Any) -> str | None:
    if category is None:
        return None
    value = getattr(category, "value", category)
    text = str(value).strip()
    return text or None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


# --------------------------------------------------------------------------- #
# 衣橱：GarmentRepository -> garments 表
# --------------------------------------------------------------------------- #
class SqlGarmentRepository:
    """刘博远 ``wardrobe.GarmentRepository`` 的 SQL 实现。

    方法签名与他 ``app/liuboyuan/wardrobe.py`` 里的协议逐字一致，
    因此 ``WardrobeService(repository=SqlGarmentRepository(db))`` 即可切换。
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    async def add(
        self, user_id: str, garment: Any, created_at: datetime | None = None
    ) -> SharedGarment:
        return repo.create_garment(
            self.db,
            user_id,
            str(getattr(garment, "image_id", "")),
            str(getattr(garment, "image_url", "")),
            _shared_tags(getattr(garment, "tags", None)),
            garment_id=getattr(garment, "garment_id", None),
        )

    async def list(
        self, user_id: str, category: Any = None
    ) -> list[SharedGarment]:
        return repo.list_garments(self.db, user_id, _category_value(category))

    async def get(self, user_id: str, garment_id: str) -> SharedGarment | None:
        return repo.get_garment(self.db, user_id, garment_id)

    async def replace(
        self, user_id: str, garment_id: str, garment: Any
    ) -> SharedGarment | None:
        return repo.update_garment_tags(
            self.db, user_id, garment_id, _shared_tags(getattr(garment, "tags", None))
        )


# --------------------------------------------------------------------------- #
# 偏好 / 喜好图 / 反馈 / 画像
# --------------------------------------------------------------------------- #
class SqlPreferencesSource:
    """``memory.PreferencesSource``：显式偏好读 ``profiles.explicit``。

    返回对方模块的 ``Preferences`` 实例（字段相同），这样
    ``MemoryService`` 内部的 ``Profile`` 校验不需要额外转换。
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self, user_id: str) -> Any:
        from app.liuboyuan.memory import Preferences as LocalPreferences

        stored: SharedPreferences = repo.get_preferences(self.db, user_id)
        return LocalPreferences(
            liked_styles=list(stored.liked_styles), avoid_tags=list(stored.avoid_tags)
        )


class SqlInspirationsAdapter:
    """喜好图 SQL 适配：记忆读最近三张，趋势采集写新图。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def recent_image_urls(self, user_id: str, limit: int = 3) -> list[str]:
        rows = repo.list_inspirations(self.db, user_id)
        return [item.image_url for item in rows[: max(0, int(limit))]]

    async def add_collected(
        self,
        user_id: str,
        *,
        image_url: str,
        tags: list[str] | None = None,
        source_url: str | None = None,
    ) -> Any | None:
        """按图片 URL 去重后写入 ``inspirations``，与内存实现口径一致。"""
        from app.liuboyuan.inspirations import default_image_ingest

        remote = str(image_url).strip()
        with self.db.session() as session:
            existing = session.scalar(
                select(InspirationRow).where(
                    InspirationRow.user_id == str(user_id),
                    InspirationRow.image_url == remote,
                )
            )
        if existing is not None:
            return None

        image_id, stored_url = await default_image_ingest(remote)
        return repo.create_inspiration(
            self.db,
            user_id,
            image_id=image_id,
            image_url=stored_url,
            tags=tags,
            source_url=source_url,
        )


class SqlFeedbackSource:
    """``memory.FeedbackSource``：反馈记录读 ``feedbacks`` 表（按 user_id 隔离）。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _to_record(self, row: FeedbackRow) -> Any:
        from app.liuboyuan.memory import FeedbackRecord

        action = str(row.action or "like")
        return FeedbackRecord(
            feedback_id=row.feedback_id,
            user_id=row.user_id,
            outfit_id=row.outfit_id,
            action="dislike" if action == "dislike" else "like",
            reason=row.reason,
            style_tags=list(row.style_tags or []),
            created_at=_aware(row.created_at or now_utc_naive()),
        )

    async def get(self, user_id: str, feedback_id: str) -> Any | None:
        with self.db.session() as session:
            row = session.scalar(
                select(FeedbackRow).where(
                    FeedbackRow.feedback_id == str(feedback_id),
                    FeedbackRow.user_id == str(user_id),
                )
            )
            return self._to_record(row) if row is not None else None

    async def list_since(self, user_id: str, since: datetime) -> list[Any]:
        threshold = _naive(since)
        with self.db.session() as session:
            rows = session.scalars(
                select(FeedbackRow)
                .where(
                    FeedbackRow.user_id == str(user_id),
                    FeedbackRow.created_at >= threshold,
                )
                .order_by(FeedbackRow.created_at)
            ).all()
            return [self._to_record(row) for row in rows]


class SqlProfileStore:
    """``memory.ProfileStore``：画像状态存 ``profiles`` 表，commit 做版本 CAS。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def load(self, user_id: str) -> Any:
        from app.liuboyuan.memory import MemoryState

        with self.db.session() as session:
            row = session.get(ProfileRow, str(user_id))
            if row is None:
                return MemoryState()
            return MemoryState(
                version=int(row.version or 0),
                learned_weights=dict(row.learned_weights or {}),
                applied_feedback_ids=list(row.applied_feedback_ids or []),
            )

    async def commit(
        self, user_id: str, state: Any, expected_version: int
    ) -> Any:
        from app.liuboyuan.memory import MemoryState, StoreConflict

        user = str(user_id)
        values = {
            "version": int(state.version),
            "learned_weights": dict(state.learned_weights),
            "applied_feedback_ids": list(state.applied_feedback_ids),
            "updated_at": now_utc_naive(),
        }
        try:
            with self.db.session() as session:
                row = session.get(ProfileRow, user)
                current = int(row.version or 0) if row is not None else 0
                if current != int(expected_version):
                    raise StoreConflict(
                        f"画像版本已变化（期望 {expected_version}，实际 {current}）"
                    )
                if row is None:
                    session.add(
                        ProfileRow(user_id=user, explicit={}, **values)
                    )
                    session.flush()
                else:
                    # 读后的版本可能已被其他实例推进，必须以条件 UPDATE 的
                    # rowcount 判定胜负，不能再用普通赋值覆盖整行。
                    result = session.execute(
                        update(ProfileRow)
                        .where(
                            ProfileRow.user_id == user,
                            ProfileRow.version == int(expected_version),
                        )
                        .values(**values)
                    )
                    if result.rowcount != 1:
                        raise StoreConflict("画像版本已变化，请重试")
        except IntegrityError as exc:
            # 两个实例同时创建首行时，由主键保证只有一个事务成功。
            raise StoreConflict("画像已被其他实例创建，请重试") from exc
        return MemoryState(
            version=int(state.version),
            learned_weights=dict(state.learned_weights),
            applied_feedback_ids=list(state.applied_feedback_ids),
        )
