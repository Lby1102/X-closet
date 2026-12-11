"""把 03 规定的跨模块函数接成多日规划的内部端口。

03 的原文：

    context.compress(messages) -> {scene, preferences, constraints, summary}
    stylist.propose(user_id, input, context, review?) -> {outfits: [{garment_ids, reason}]}
    review.check(user_id, draft, weather, profile)     -> {passed, issues: [{garment_id, reason}]}

多日规划内部是「按天、且带一条额外约束（allowed_garment_ids）」地调用生成器的，
所以中间需要一层翻译。把翻译放在这里的好处：

    * 唐睿彬 / 徐宇飞交付的是 03 形状的函数，本模块不做任何改动就能接上；
    * 本地 Mock（``RuleStylist`` / ``RuleReviewer``）继续可用，测试不依赖别人。

注意：真实生成器如果忽略 ``context["allowed_garment_ids"]``，适配器会**判为无解**
（``return [], ""``），而不是返回一套超出行李上限的搭配 —— 04 的验收要求
「去重后单品数不超过上限」，宁可失败也不能超。
"""

from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable, Iterable, Protocol

from app.shared.models import (
    OutfitDraft,
    Preferences,
    Profile,
    RecommendationDraft,
    ReviewResult,
    Weather,
)

__all__ = ["ReviewPortAdapter", "StylistPortAdapter"]

ProfileProvider = Callable[[str], Any]
ProposeFn = Callable[..., Any]
CheckFn = Callable[..., Any]


async def _maybe_await(value: Any) -> Any:
    """兼容 ``def`` 与 ``async def`` 两种实现（别人可能写成同步函数）。"""
    if inspect.isawaitable(value):
        return await value
    return value


def _as_draft(value: Any) -> RecommendationDraft:
    if isinstance(value, RecommendationDraft):
        return value
    if isinstance(value, dict):
        return RecommendationDraft.model_validate(value)
    dump = getattr(value, "model_dump", None)
    if dump is not None:
        return RecommendationDraft.model_validate(dump())
    raise TypeError(f"无法识别的搭配草案类型：{type(value)!r}")


def _as_review(value: Any) -> ReviewResult:
    if isinstance(value, ReviewResult):
        return value
    if isinstance(value, dict):
        return ReviewResult.model_validate(value)
    dump = getattr(value, "model_dump", None)
    if dump is not None:
        return ReviewResult.model_validate(dump())
    raise TypeError(f"无法识别的复核结果类型：{type(value)!r}")


class StylistPortAdapter:
    """``stylist.propose`` → 多日规划的单日生成端口。

    ``propose`` 的签名按 03：``propose(user_id, input, context, review?)``；
    ``input`` 传当天的 ``{date, scene}``，``context`` 里带天气、候选、禁忌与限制集。
    """

    def __init__(
        self,
        propose: ProposeFn,
        *,
        profile_provider: ProfileProvider | None = None,
    ) -> None:
        self._propose = propose
        self._profile_provider = profile_provider

    async def propose(
        self,
        *,
        user_id: str,
        day: Any,
        weather: Weather,
        candidates: list[Any],
        avoid_tags: Iterable[str],
        allowed: set[str] | None = None,
    ) -> tuple[list[str], str]:
        day_date = getattr(day, "date", None)
        day_scene = getattr(day, "scene", "")
        context: dict[str, Any] = {
            "date": day_date.isoformat() if hasattr(day_date, "isoformat") else day_date,
            "scene": day_scene,
            "weather": weather,
            "garments": list(candidates),
            "avoid_tags": [str(item) for item in avoid_tags],
            "allowed_garment_ids": None if allowed is None else sorted(allowed),
        }
        if self._profile_provider is not None:
            context["profile"] = await _maybe_await(self._profile_provider(user_id))

        payload = {
            "date": context["date"],
            "scene": day_scene,
            "city": getattr(weather, "city", None),
        }
        draft = _as_draft(
            await _maybe_await(self._propose(user_id, payload, context, None))
        )
        if not draft.outfits:
            return [], ""

        outfit = draft.outfits[0]
        garment_ids = list(outfit.garment_ids)
        if allowed is not None:
            kept = [garment_id for garment_id in garment_ids if garment_id in allowed]
            if len(kept) != len(garment_ids):
                # 真实生成器没理会限制集：宁可判无解，也不返回超限搭配
                return [], ""
            garment_ids = kept
        return garment_ids, outfit.reason


class ReviewPortAdapter:
    """``review.check`` → 多日规划的单日复核端口。

    ``known``（本地已知的 garment_id 集合）不传给真实复核器：03 规定复核模块
    **自己按 user_id 查衣橱**，多传一份反而可能掩盖真实数据源的问题。
    """

    def __init__(
        self,
        check: CheckFn,
        *,
        profile_provider: ProfileProvider | None = None,
    ) -> None:
        self._check = check
        self._profile_provider = profile_provider

    async def check(
        self,
        *,
        user_id: str,
        garment_ids: list[str],
        weather: Weather,
        avoid_tags: Iterable[str],
        known: set[str],
    ) -> tuple[bool, list[str]]:
        if not garment_ids:
            return False, ["搭配为空"]

        draft = RecommendationDraft(
            outfits=[OutfitDraft(garment_ids=list(garment_ids), reason="")]
        )
        if self._profile_provider is not None:
            profile = await _maybe_await(self._profile_provider(user_id))
        else:
            profile = Profile(explicit=Preferences(avoid_tags=[str(t) for t in avoid_tags]))

        result = _as_review(
            await _maybe_await(self._check(user_id, draft, weather, profile))
        )
        issues = [f"{item.garment_id}: {item.reason}" for item in result.issues]
        if not result.passed and not issues:
            issues = ["复核未通过（未给出具体原因）"]
        return result.passed, issues
