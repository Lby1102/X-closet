"""推荐模块的类型入口：一律指向 ``app.shared.models``。

PR #2 自带了一套 ``Job`` / ``Weather`` / ``Profile`` / ``Recommendation`` 等模型，
与 02 的共享契约重复。收敛后这里只剩**别名**：

    ChatMessage      -> ConversationMessage      （02 的 messages[i]）
    RecommendationRequest -> RecommendationCreateRequest  （02 的 POST /recommendations 请求体）

保留这个模块是为了让 ``services.py`` / ``adapters.py`` / ``context.py`` 的 import 行
继续可读；改字段一律改 ``app/shared/models.py``。
"""

from __future__ import annotations

from app.shared.models import (
    Candidate,
    CompressedContext,
    ConversationMessage as ChatMessage,
    Garment,
    Job,
    JobStatus,
    MessageRole,
    Outfit,
    Preferences,
    Profile,
    Recommendation,
    RecommendationCreateRequest as RecommendationRequest,
    RecommendationDraft,
    ReviewIssue,
    ReviewResult,
    Scene,
    Tags,
    Trend,
    Weather,
)

__all__ = [
    "Candidate",
    "ChatMessage",
    "CompressedContext",
    "Garment",
    "Job",
    "JobStatus",
    "MessageRole",
    "Outfit",
    "Preferences",
    "Profile",
    "Recommendation",
    "RecommendationDraft",
    "RecommendationRequest",
    "ReviewIssue",
    "ReviewResult",
    "Scene",
    "Tags",
    "Trend",
    "Weather",
]
