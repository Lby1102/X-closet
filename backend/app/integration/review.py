"""复核端口（03 的 ``review.check``）：以「用户已确认入库的衣橱」为唯一依据。

03 原文：

    review.check(user_id, draft, weather, profile) -> {passed, issues: [{garment_id, reason}]}

徐宇飞的真实复核器（PR #4）与本地实现共用这个签名，因此装配时二选一：

    services = build_services(settings, review=徐宇飞的检查器)     # 真实复核
    services = build_services(settings)                            # 默认：本文件的 SQL 版

本实现只读 :class:`~app.integration.sql_storage.SqlGarmentRepository` 背后的
``garments`` 表（经刘博远的 ``WardrobeService.list``），所以「入库查询、推荐、复核」
读到的是同一个 ``garment_id``；别人的单品不在 ``list(user_id)`` 里，自然判不通过。

``calls`` 保留每次调用的实际入参与结果（徐宇飞在群里要求的「复核调用记录」），
测试与联调可以直接断言。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.shared.models import ReviewIssue, ReviewResult

__all__ = ["SqlWardrobeReview"]

logger = logging.getLogger(__name__)


def _outfit_ids(outfit: Any) -> list[str]:
    if isinstance(outfit, dict):
        return [str(item) for item in outfit.get("garment_ids", [])]
    return [str(item) for item in getattr(outfit, "garment_ids", []) or []]


class SqlWardrobeReview:
    """``review.check`` 的骨架实现：草案里的单品必须都在当前用户衣橱里。"""

    def __init__(self, wardrobe: Any, *, keep_calls: int = 500) -> None:
        self.wardrobe = wardrobe
        self._keep = max(1, int(keep_calls))
        #: 每次调用的留痕：user_id / 被检查的 garment_id / 结果 / 时间
        self.calls: list[dict[str, Any]] = []

    async def check(
        self,
        user_id: str,
        draft: Any,
        weather: Any = None,
        profile: Any = None,
    ) -> ReviewResult:
        confirmed = await self.wardrobe.list(user_id)
        allowed = {str(getattr(item, "garment_id", "")) for item in confirmed}

        checked: list[str] = []
        issues: list[ReviewIssue] = []
        for outfit in getattr(draft, "outfits", None) or []:
            for garment_id in _outfit_ids(outfit):
                checked.append(garment_id)
                if garment_id not in allowed:
                    issues.append(
                        ReviewIssue(
                            garment_id=garment_id,
                            reason="当前用户的已确认衣橱中没有这件单品，请从该衣橱选择替代单品。",
                        )
                    )

        result = ReviewResult(passed=not issues, issues=issues)
        # 同一件单品可能出现在两套搭配里，留痕只记一次（保持出现顺序）
        self._record(user_id, list(dict.fromkeys(checked)), result, weather)
        return result

    # ------------------------------------------------------------------ #
    # 调用留痕
    # ------------------------------------------------------------------ #
    def _record(
        self, user_id: str, garment_ids: list[str], result: ReviewResult, weather: Any
    ) -> None:
        self.calls.append(
            {
                "user_id": str(user_id),
                "garment_ids": list(garment_ids),
                "passed": result.passed,
                "issues": [issue.model_dump() for issue in result.issues],
                "weather": getattr(weather, "apparent_temp_c", None),
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        if len(self.calls) > self._keep:
            del self.calls[: len(self.calls) - self._keep]
