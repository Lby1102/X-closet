"""基础偏好（02 · ``GET/PUT /preferences``）。

显式偏好（``liked_styles`` / ``avoid_tags``）落在 Profile 表，供刘博远的偏好记忆
与唐睿彬的推荐读取。02：用户明确禁忌优先于学习到的偏好。

持久化由 ``app.db.repositories`` 实现（郭子骏统一维护表结构），这里是何梓森
模块的业务入口，便于以后加规则（例如合并、校验长度）而不影响调用方。
"""

from __future__ import annotations

from typing import Iterable

from app.core.db import Database
from app.db import repositories as repo
from app.shared.models import Preferences

__all__ = ["get_preferences", "put_preferences"]


def get_preferences(db: Database, user_id: str) -> Preferences:
    """读当前用户的显式偏好；未设置过返回两个空数组（02：数组省略返回 []）。"""
    return repo.get_preferences(db, user_id)


def put_preferences(
    db: Database,
    user_id: str,
    liked_styles: Iterable[str],
    avoid_tags: Iterable[str],
) -> Preferences:
    """整体替换显式偏好（02：PUT 提交完整字段）。"""
    return repo.put_preferences(db, user_id, liked_styles, avoid_tags)
