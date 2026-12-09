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
from app.db.models import FeedbackRow, ProfileRow
from app.shared.models import Garment as SharedGarment
from app.shared.models import Preferences as SharedPreferences
from app.shared.models import Tags as SharedTags

__all__ = [
    "SqlFeedbackSource",
    "SqlGarmentRepository",
    "SqlInspirationRepository",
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


class SqlInspirationRepository:
    """刘博远 ``inspirations.InspirationRepository`` 的 SQL 实现。

    ``inspirations`` 表既是 ``GET /inspirations`` 的数据源，也是趋势采集的落地点
    （``InspirationsService.add_collected`` -> 本仓库 ``add``）。去重口径与内存实现
    一致：按 ``_normalize_url`` 归一化后比较。
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    async def add(self, user_id: str, inspiration: Any, created_at: datetime) -> Any:
        repo.create_inspiration(
            self.db,
            user_id,
            image_id=str(getattr(inspiration, "image_id", "")),
            image_url=str(getattr(inspiration, "image_url", "")),
            tags=list(getattr(inspiration, "tags", []) or []),
            source_url=getattr(inspiration, "source_url", None),
            created_at=_naive(created_at) if created_at else None,
        )
        return inspiration

    async def list_desc(self, user_id: str, limit: int | None = None) -> list[Any]:
        rows = repo.list_inspirations(self.db, user_id)
        if limit is not None:
            if limit <= 0:
                return []
            rows = rows[: int(limit)]
        return rows

    async def find_by_source_url(self, user_id: str, source_url: str) -> Any | None:
        from app.liuboyuan.inspirations import _normalize_url

        target = _normalize_url(source_url)
        for row in repo.list_inspirations(self.db, user_id):
            if row.source_url and _normalize_url(row.source_url) == target:
                return row
        return None

    async def find_by_image_url(self, user_id: str, image_url: str) -> Any | None:
        from app.liuboyuan.inspirations import _normalize_url

        target = _normalize_url(image_url)
        for row in repo.list_inspirations(self.db, user_id):
            if _normalize_url(row.image_url) == target:
                return row
        return None


class SqlInspirationsAdapter:
    """``memory`` / ``trends`` 注入的喜好图端口，底层是 ``inspirations`` 表。

    * ``recent_image_urls``：推荐读取“最近三张”；
    * ``add_collected``：趋势采集写入（去重、标签归一化、来源 URL 校验仍由刘博远的
      ``InspirationsService`` 负责，这里只替换持久化实现，避免两套规则漂移）。
    """

    def __init__(self, db: Database) -> None:
        from app.liuboyuan.inspirations import InspirationsService

        self.db = db
        self._service = InspirationsService(repository=SqlInspirationRepository(db))

    async def recent_image_urls(self, user_id: str, limit: int = 3) -> list[str]:
        return await self._service.recent_image_urls(user_id, limit)

    async def add_collected(
        self,
        user_id: str,
        *,
        image_url: str,
        tags: list[str] | None = None,
        source_url: str | None = None,
    ) -> Any | None:
        return await self._service.add_collected(
            user_id, image_url=image_url, tags=tags, source_url=source_url
        )

    def __getattr__(self, name: str) -> Any:
        """其余方法（``create`` / ``list_items``）直接转给服务实现。"""
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._service, name)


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
        """原子 CAS：``UPDATE ... WHERE version = expected``，不再「先读后写」。

        两个实例同时读到 v0 时，只有先落库的那条能拿到 ``rowcount == 1``；
        另一条命中 0 行，回读发现版本已变 -> ``StoreConflict``，不会静默覆盖。
        """
        from app.liuboyuan.memory import MemoryState, StoreConflict

        user = str(user_id)
        expected = int(expected_version)
        new_version = int(state.version)
        weights = dict(state.learned_weights)
        applied = list(state.applied_feedback_ids)
        now = now_utc_naive()

        with self.db.session() as session:
            row = session.get(ProfileRow, user)
            if row is None and expected != 0:
                raise StoreConflict(f"画像不存在，但期望版本是 {expected}")

            result = session.execute(
                update(ProfileRow)
                .where(
                    ProfileRow.user_id == user,
                    ProfileRow.version == expected,
                )
                .values(
                    version=new_version,
                    learned_weights=weights,
                    applied_feedback_ids=applied,
                    updated_at=now,
                )
            )
            if result.rowcount == 1:
                return MemoryState(
                    version=new_version,
                    learned_weights=weights,
                    applied_feedback_ids=applied,
                )

            # 0 行：要么画像行还不存在（首次提交），要么版本已被别人推进
            if row is None:
                session.add(
                    ProfileRow(
                        user_id=user,
                        version=new_version,
                        explicit={},
                        learned_weights=weights,
                        applied_feedback_ids=applied,
                        updated_at=now,
                    )
                )
                try:
                    session.flush()
                except IntegrityError as exc:
                    # 并发首次提交：另一个实例先插入了，交给调用方重读后重试
                    raise StoreConflict("画像已被并发创建，请重读后重试") from exc
                return MemoryState(
                    version=new_version,
                    learned_weights=weights,
                    applied_feedback_ids=applied,
                )

            session.refresh(row)
            current = int(row.version or 0)
            raise StoreConflict(
                f"画像版本已变化（期望 {expected}，实际 {current}）"
            )
