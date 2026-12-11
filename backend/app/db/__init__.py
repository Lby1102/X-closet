"""ORM 表定义包（导入即注册到 ``Base.metadata``）。"""

from __future__ import annotations

from .models import (
    FeedbackRow,
    GarmentRow,
    IdempotencyRow,
    ImageRow,
    InspirationRow,
    JobRow,
    OutfitRow,
    PlanRow,
    ProfileRow,
    RecommendationRow,
    UserRow,
)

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
