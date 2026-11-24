"""契约占位实现（MOCK）：让前端在其他人交付前就能跑通全链路。

**这不是谁的最终实现**。每个函数都写明了归属，负责人的真实实现合入后，用
``app.state.services.jobs.register("garment_analysis", 真实handler)`` 覆盖即可
（``JobService.register`` 允许覆盖并会打日志）。

刘博远的 ``app.liuboyuan`` 存在时，``garment_analysis`` 会自动改走他的真实识别实现
（见 ``app/api/legacy_bridge.py``），不需要改这里。
"""

from __future__ import annotations

import hashlib
import types
from typing import Any, Awaitable, Callable

from app.core.errors import ApiError, InvalidInput, NotFound, WardrobeEmpty
from app.db import repositories as repo
from app.guozijun.jobs import JobContext
from app.guozijun.planning import RuleStylist, _DayInput  # noqa: PLC2701 - 复用规则搭配
from app.shared.models import Category, Tags, Warmth

__all__ = ["MOCK_HANDLERS", "heuristic_tags"]

Handler = Callable[[JobContext], Awaitable[dict[str, Any]]]

_COLORS = ("white", "black", "navy", "beige", "olive", "grey")
_CATEGORIES = (Category.top, Category.bottom, Category.dress, Category.shoes, Category.outerwear)
_WARMTH = (Warmth.light, Warmth.medium, Warmth.warm)
_STYLES = ("casual", "minimal", "commute")


def heuristic_tags(image_id: str) -> Tags:
    """确定性假标签：同一张图永远得到同一组标签，便于复现验收。"""
    digest = hashlib.sha1(image_id.encode("utf-8")).hexdigest()
    return Tags(
        category=_CATEGORIES[int(digest[0:2], 16) % len(_CATEGORIES)],
        color=_COLORS[int(digest[2:4], 16) % len(_COLORS)],
        pattern=None,
        fit="regular",
        warmth=_WARMTH[int(digest[4:6], 16) % len(_WARMTH)],
        style_tags=[_STYLES[int(digest[6:8], 16) % len(_STYLES)]],
    )


# --------------------------------------------------------------------------- #
# 刘博远：识别与衣橱
# --------------------------------------------------------------------------- #
def garment_analysis(services: Any) -> Handler:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("calling_vision_api")
        image = await services.images.get(ctx.user_id, str(ctx.param("image_id") or ""))
        tags = heuristic_tags(image.image_id)
        ctx.add_warning("识别为契约占位实现（MOCK），真实视觉模型由刘博远接入")
        return {"image_id": image.image_id, "tags": tags.model_dump(mode="json")}

    return handler


def inspiration_collection(services: Any) -> Handler:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("collecting_sources")
        ctx.add_warning(
            "趋势采集为契约占位实现（MOCK）：需要配置 TREND_SOURCES，"
            "真实抓取由刘博远交付"
        )
        return {"added_count": 0}

    return handler


# --------------------------------------------------------------------------- #
# 唐睿彬：多模态推荐
# --------------------------------------------------------------------------- #
def recommendation(services: Any) -> Handler:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("querying_weather")
        city = str(ctx.param("city") or "")
        date = ctx.param("date")
        weather = await services.weather.get(city, date)

        ctx.set_stage("loading_candidates")
        garments = repo.list_garments(services.db, ctx.user_id)
        if not garments:
            raise WardrobeEmpty("衣橱为空，无法推荐")

        ctx.set_stage("generating_outfits")
        prefer = repo.get_preferences(services.db, ctx.user_id)
        stylist = RuleStylist()
        outfits: list[tuple[list[str], str]] = []
        for index in range(2):  # 02：默认给两套
            day = _DayInput(index=index, date=weather.date, scene="casual")
            garment_ids, reason = await stylist.propose(
                user_id=ctx.user_id,
                day=day,
                weather=weather,
                candidates=garments,
                avoid_tags=prefer.avoid_tags,
            )
            if garment_ids:
                outfits.append((garment_ids, reason))
        if not outfits:
            raise ApiError("约束下无法生成搭配", code="NO_VALID_OUTFIT")

        ctx.set_stage("saving_result")
        result = repo.save_recommendation(
            services.db,
            ctx.user_id,
            outfits,
            warnings=["推荐为契约占位实现（MOCK），真实多模态生成由唐睿彬交付"],
            weather_snapshot=weather.model_dump(mode="json"),
        )
        ctx.add_warning("推荐为契约占位实现（MOCK），真实多模态生成由唐睿彬交付")
        return result.model_dump(mode="json")

    return handler


# --------------------------------------------------------------------------- #
# 徐宇飞：虚拟试穿
# --------------------------------------------------------------------------- #
def tryon(services: Any) -> Handler:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("checking_person_image")
        person = await services.images.get(
            ctx.user_id, str(ctx.param("person_image_id") or "")
        )
        outfit_id = str(ctx.param("outfit_id") or "")
        garment_id = str(ctx.param("garment_id") or "")

        outfit = repo.get_outfit(services.db, ctx.user_id, outfit_id)
        if outfit is None:
            raise NotFound(f"搭配不存在：{outfit_id}")
        if garment_id not in outfit.garment_ids:
            raise InvalidInput("garment_id 必须出现在 outfit_id 中")

        ctx.set_stage("calling_tryon_api")
        from app.db.repositories import new_id

        ctx.add_warning("试穿为契约占位实现（MOCK），直接回传人像；真实生成由徐宇飞交付")
        return {
            "tryon_id": new_id("tryon"),
            "image_id": person.image_id,
            "image_url": person.image_url,
        }

    return handler


# --------------------------------------------------------------------------- #
# 何梓森 / 刘博远：反馈后的记忆更新
# --------------------------------------------------------------------------- #
def memory_update(services: Any) -> Handler:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        ctx.set_stage("loading_feedback")
        version = repo.bump_profile_version(services.db, ctx.user_id)
        ctx.set_stage("saving_profile")
        ctx.add_warning("偏好记忆为契约占位实现（MOCK），真实权重由刘博远交付")
        return {"profile_version": version}

    return handler


#: job_type -> 工厂（工厂拿 Services，返回 handler）
MOCK_HANDLERS: dict[str, Callable[[Any], Handler]] = {
    "garment_analysis": garment_analysis,
    "inspiration_collection": inspiration_collection,
    "recommendation": recommendation,
    "tryon": tryon,
    "memory_update": memory_update,
}
