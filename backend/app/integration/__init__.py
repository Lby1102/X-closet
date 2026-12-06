"""统一数据源与装配（郭子骏）。

这个包是「骨架 ↔ 各模块」之间唯一的粘合层，负责把 SQL 表接成对方定义好的端口：

    app/integration/sql_storage.py
        SqlGarmentRepository   -> 刘博远 ``wardrobe.GarmentRepository``（garments 表）
        SqlPreferencesSource   -> 刘博远 ``memory.PreferencesSource``（profiles.explicit）
        SqlInspirationsAdapter -> 刘博远 ``memory`` 的最近三张喜好图（inspirations 表）
        SqlFeedbackSource      -> 刘博远 ``memory.FeedbackSource``（feedbacks 表）
        SqlProfileStore        -> 刘博远 ``memory.ProfileStore``（profiles 表，版本 CAS）
    app/integration/review.py
        SqlWardrobeReview      -> 03 的 ``review.check(user_id, draft, weather, profile)``

所有读写最终落到 ``app.db.repositories``（衣橱）与同一张表，**不存在第二份内存衣橱**。
装配入口见 ``app/guozijun/bootstrap.py:build_services``。
"""

from __future__ import annotations

__all__ = ["review", "sql_storage"]
