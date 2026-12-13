"""徐宇飞复核器（PR #4）的接入适配。

PR #4 把复核实现放在 ``backend/xuyufei-review/``，目录名带连字符，不能直接 ``import``；
本文件用 importlib 按**包路径**加载它（``review/checker.py`` 里有相对 import，必须按包加载），
并满足它对外部世界的唯一要求：

    review.wardrobe.configure_confirmed_wardrobe_loader(loader)

loader 由装配层提供，指向刘博远的 ``WardrobeService.list(user_id)``（底层是 ``garments`` 表），
所以复核、推荐、入库查询读的是**同一个数据源**，别人家的单品拿不到。

适配器对外暴露与内置 :class:`app.integration.review.SqlWardrobeReview` 相同的接口
（``check`` + ``calls``），因此 ``services.review`` 可以在两者之间无缝切换：

    XCLOSET_REVIEW_BACKEND=auto      # 有 PR#4 就用，没有就用内置 SQL 版（默认）
    XCLOSET_REVIEW_BACKEND=external  # 强制用徐宇飞实现（缺失时报错）
    XCLOSET_REVIEW_BACKEND=sql       # 强制用内置实现
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.shared.models import RecommendationDraft, ReviewResult

__all__ = ["ExternalReview", "default_root", "is_available", "load_module"]

logger = logging.getLogger(__name__)

_MODULE_NAME = "xuyufei_review"

#: 复核器在没有天气/画像时使用的中性输入（不触发任何天气规则）
NEUTRAL_WEATHER = {"apparent_temp_c": 20.0, "rain_probability": 0, "wind_kph": 0.0}
NEUTRAL_PROFILE = {"explicit": {"liked_styles": [], "avoid_tags": []}}


def default_root() -> Path:
    """``backend/xuyufei-review``（相对本文件定位，不依赖 cwd）。"""
    return Path(__file__).resolve().parents[2] / "xuyufei-review"


def is_available(root: Path | str | None = None) -> bool:
    base = Path(root) if root is not None else default_root()
    return (base / "review" / "__init__.py").is_file()


def load_module(root: Path | str | None = None) -> Any | None:
    """按包加载 PR #4 的 ``review``；不存在时返回 None。"""
    base = Path(root) if root is not None else default_root()
    init = base / "review" / "__init__.py"
    if not init.is_file():
        return None
    if _MODULE_NAME in sys.modules:
        return sys.modules[_MODULE_NAME]
    spec = importlib.util.spec_from_file_location(
        _MODULE_NAME, init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - 路径异常
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:  # pragma: no cover - 对方代码报错时不拖垮装配
        sys.modules.pop(_MODULE_NAME, None)
        raise
    return module


def _payload(value: Any, default: dict[str, Any]) -> dict[str, Any]:
    if value is None:
        return dict(default)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return dict(value)


class ExternalReview:
    """把徐宇飞的 ``review.check`` 包成骨架的复核端口。"""

    def __init__(
        self,
        wardrobe: Any,
        *,
        module: Any = None,
        root: Path | str | None = None,
        keep_calls: int = 500,
    ) -> None:
        self.wardrobe = wardrobe
        self.module = module if module is not None else load_module(root)
        if self.module is None:
            raise RuntimeError(
                "未找到徐宇飞的复核器（backend/xuyufei-review/review）；"
                "请改用 XCLOSET_REVIEW_BACKEND=sql 或先合入 PR #4"
            )
        self._keep = max(1, int(keep_calls))
        #: 与 SqlWardrobeReview 对齐的调用留痕，供联调/验收断言
        self.calls: list[dict[str, Any]] = []

    # ---- 端口 ------------------------------------------------------------ #
    async def check(
        self,
        user_id: str,
        draft: Any,
        weather: Any = None,
        profile: Any = None,
    ) -> ReviewResult:
        if isinstance(draft, dict):
            draft = RecommendationDraft.model_validate(draft)
        outfits = list(getattr(draft, "outfits", None) or [])
        if not outfits:
            # 没有搭配就没有可复核的单品；与内置实现保持一致（passed=True）
            result = ReviewResult(passed=True, issues=[])
            self._record(user_id, [], result)
            return result

        draft_payload = _payload(draft, {"outfits": []})
        weather_payload = _payload(weather, NEUTRAL_WEATHER)
        profile_payload = _payload(profile, NEUTRAL_PROFILE)

        # PR #4 用模块级 loader 取衣橱；用它的上下文管理器做「本次调用内」的绑定，
        # 不会和其他 app 实例/测试互相串数据。
        with self._bind_loader(self._loader):
            raw = await self.module.check(
                user_id, draft_payload, weather_payload, profile_payload
            )

        result = ReviewResult.model_validate(
            raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        )
        garment_ids = list(
            dict.fromkeys(
                str(garment_id)
                for outfit in outfits
                for garment_id in getattr(outfit, "garment_ids", []) or []
            )
        )
        self._record(user_id, garment_ids, result)
        return result

    # ---- 内部 ------------------------------------------------------------ #
    def _bind_loader(self, loader: Any) -> Any:
        """把 loader 绑定到本次调用的上下文。

        PR #4 的 ``__init__`` 只导出了 ``configure/clear``，上下文管理器
        ``using_confirmed_wardrobe_loader`` 在子模块 ``review.wardrobe`` 里，
        因此按「模块 → 子模块 → 显式配置」三级回退。
        """
        for holder in (self.module, getattr(self.module, "wardrobe", None)):
            ctx = getattr(holder, "using_confirmed_wardrobe_loader", None)
            if callable(ctx):
                return ctx(loader)

        module = self.module

        @contextmanager
        def _explicit() -> Iterator[None]:
            module.configure_confirmed_wardrobe_loader(loader)
            try:
                yield
            finally:
                module.clear_confirmed_wardrobe_loader()

        return _explicit()

    def _loader(self, user_id: str) -> Any:
        """PR #4 的衣橱加载器：返回**当前用户已确认**的单品 dict 列表。"""

        async def _load() -> list[dict[str, Any]]:
            items = await self.wardrobe.list(user_id)
            return [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
                for item in items
            ]

        return _load()

    def _record(
        self, user_id: str, garment_ids: list[str], result: ReviewResult
    ) -> None:
        self.calls.append(
            {
                "user_id": str(user_id),
                "garment_ids": list(garment_ids),
                "passed": result.passed,
                "issues": [issue.model_dump() for issue in result.issues],
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "backend": "xuyufei-review",
            }
        )
        logger.info(
            "review call backend=xuyufei-review user=%s passed=%s issue_count=%d",
            user_id,
            result.passed,
            len(result.issues),
        )
        if len(self.calls) > self._keep:
            del self.calls[: len(self.calls) - self._keep]
