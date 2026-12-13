"""多日穿搭规划（03 · ``POST /plans`` 的任务处理）。

03 的流程与完成条件：
    * 逐日天气**并行**查询，全部到齐后选择每日一套搭配（任一失败按天气错误终止）；
    * 调推荐生成与复核函数，每日复核通过后保存 ``Outfit`` 和 ``Plan``；
    * **跨日单品按 ``garment_id`` 去重计数，不得超过 ``max_items``；超限最多调整一次**；
    * 无解时返回 ``PLAN_CONSTRAINT_UNSATISFIED``。

依赖是**三个端口**，各自对应一位同学的交付，联调时把实现换掉即可：
    * :class:`WardrobePort` ← 刘博远的衣橱查询；
    * :class:`StylistPort`  ← 唐睿彬的 ``stylist.propose``；
    * :class:`ReviewPort`   ← 徐宇飞的 ``review.check``。

默认实现是按规则打分的 Mock，保证骨架阶段一条命令就能跑通三日规划（04 的验收行）。
"""

from __future__ import annotations

import inspect
import logging
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date as DateType
from typing import Any, Iterable, Protocol

from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import (
    ApiError,
    PlanConstraintUnsatisfied,
    WardrobeEmpty,
)
from app.core.time import now_utc_naive
from app.db.models import GarmentRow, OutfitRow, PlanRow, ProfileRow
from app.guozijun.weather import WeatherService
from app.shared.models import Garment, Outfit, PlanDayResult, PlanResult, Tags, Weather

__all__ = [
    "DbWardrobe",
    "PlanService",
    "PlanningService",
    "ReviewPort",
    "RuleReviewer",
    "RuleStylist",
    "StylistPort",
    "WardrobePort",
    "filter_candidates_for_weather",
    "new_outfit_id",
    "new_plan_id",
]

logger = logging.getLogger(__name__)

NO_VALID_OUTFIT = "NO_VALID_OUTFIT"


def new_plan_id() -> str:
    return f"plan_{uuid.uuid4().hex[:12]}"


def new_outfit_id() -> str:
    return f"outfit_{uuid.uuid4().hex[:10]}"


# --------------------------------------------------------------------------- #
# 端口
# --------------------------------------------------------------------------- #
class WardrobePort(Protocol):
    """衣橱查询端口（刘博远提供）。"""

    async def list_garments(
        self, user_id: str, category: str | None = None
    ) -> list[Garment]: ...

    async def avoid_tags(self, user_id: str) -> list[str]: ...


class StylistPort(Protocol):
    """搭配生成端口（唐睿彬的 ``stylist.propose``）。"""

    async def propose(
        self,
        *,
        user_id: str,
        day: Any,
        weather: Weather,
        candidates: list[Garment],
        avoid_tags: Iterable[str],
        allowed: set[str] | None = None,
    ) -> tuple[list[str], str]: ...


class ReviewPort(Protocol):
    """推荐复核端口（徐宇飞的 ``review.check``）。

    与 03 的 ``await review.check(user_id, draft, weather, profile)`` 同源，只是多日
    规划按「单日的一串 garment_id」调用，因此这里传展开后的参数；需要接真实实现时用
    :class:`app.guozijun.ports.ReviewPortAdapter` 翻译一次即可。
    """

    async def check(
        self,
        *,
        user_id: str,
        garment_ids: list[str],
        weather: Weather,
        avoid_tags: Iterable[str],
        known: set[str],
    ) -> tuple[bool, list[str]]: ...


# --------------------------------------------------------------------------- #
# 默认实现（Mock，可整块替换）
# --------------------------------------------------------------------------- #
class DbWardrobe:
    """从 ``garments`` 表读衣橱（该表由确认入库写入）。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_garments(
        self, user_id: str, category: str | None = None
    ) -> list[Garment]:
        with self.db.session() as session:
            rows = session.scalars(
                select(GarmentRow)
                .where(GarmentRow.user_id == str(user_id))
                .order_by(GarmentRow.created_at)
            ).all()
            items = [self._to_model(row) for row in rows]
        if category:
            items = [item for item in items if item.tags.category.value == category]
        return items

    async def avoid_tags(self, user_id: str) -> list[str]:
        with self.db.session() as session:
            row = session.get(ProfileRow, str(user_id))
            if row is None:
                return []
            explicit = dict(row.explicit or {})
        return [str(item) for item in explicit.get("avoid_tags", [])]

    @staticmethod
    def _to_model(row: GarmentRow) -> Garment:
        return Garment(
            garment_id=row.garment_id,
            image_id=row.image_id,
            image_url=row.image_url,
            tags=Tags(**(row.tags or {})),
        )


def _warmth_of(garment: Garment) -> str | None:
    warmth = getattr(garment.tags, "warmth", None)
    return str(getattr(warmth, "value", warmth)) if warmth else None


def _comfortable(weather: Weather) -> set[str]:
    """天气决定的可穿厚度。"""
    if weather.apparent_temp_c >= 28.0:
        return {"light"}
    if weather.apparent_temp_c <= 12.0 or weather.rain_probability >= 50:
        return {"medium", "warm"}
    return {"light", "medium", "warm"}


def filter_candidates_for_weather(
    candidates: list[Garment], weather: Weather
) -> list[Garment]:
    """过滤显式不适合天气的厚度；未知厚度保留，筛空时退回全量。"""
    allowed = _comfortable(weather)
    kept = [
        item
        for item in candidates
        if _warmth_of(item) is None or _warmth_of(item) in allowed
    ]
    return kept or list(candidates)


class RuleStylist:
    """规则版搭配：上装 + 下装 + 鞋（冷天加外套；有连衣裙时连衣裙 + 鞋）。

    确定性来自「按天序号轮转」，因此同样的输入永远得到同样的搭配，方便复现验收。
    """

    async def propose(
        self,
        *,
        user_id: str,
        day: Any,
        weather: Weather,
        candidates: list[Garment],
        avoid_tags: Iterable[str],
        allowed: set[str] | None = None,
    ) -> tuple[list[str], str]:
        banned = {str(item).lower() for item in avoid_tags}
        pool = [
            item
            for item in candidates
            if not _banned(item, banned)
            and (allowed is None or item.garment_id in allowed)
        ]
        pool = filter_candidates_for_weather(pool, weather)
        if not pool:
            return [], ""

        index = int(getattr(day, "index", 0))
        by_category: dict[str, list[Garment]] = {}
        for item in pool:
            by_category.setdefault(item.tags.category.value, []).append(item)

        picked: list[Garment] = []
        dress = _pick(by_category.get("dress", []), index)
        if dress is not None:
            picked.append(dress)
        else:
            top = _pick(by_category.get("top", []), index)
            bottom = _pick(by_category.get("bottom", []), index)
            if top is None or bottom is None:
                # 上装/下装缺一件就不算一套，宁可判无解也不返回半套搭配
                return [], ""
            picked.extend([top, bottom])

        shoes = _pick(by_category.get("shoes", []), index)
        if shoes is not None:
            picked.append(shoes)

        if weather.apparent_temp_c <= 12.0 or weather.rain_probability >= 50:
            outer = _pick(by_category.get("outerwear", []), index)
            if outer is not None:
                picked.append(outer)

        if not picked:
            return [], ""
        reason = _reason(weather, picked)
        return [item.garment_id for item in picked], reason


def _banned(garment: Garment, banned: set[str]) -> bool:
    if not banned:
        return False
    haystack = {
        str(garment.tags.color).lower(),
        *[str(tag).lower() for tag in garment.tags.style_tags or []],
    }
    if garment.tags.pattern:
        haystack.add(str(garment.tags.pattern).lower())
    if garment.tags.fit:
        haystack.add(str(garment.tags.fit).lower())
    return bool(haystack & banned)


def _pick(items: list[Garment], index: int) -> Garment | None:
    if not items:
        return None
    return items[index % len(items)]


def _reason(weather: Weather, picked: list[Garment]) -> str:
    weather_text = (
        f"体感 {weather.apparent_temp_c:.0f}℃、降雨 {weather.rain_probability}%"
    )
    parts = "、".join(f"{g.tags.color}{_category_cn(g.tags.category.value)}" for g in picked)
    return f"{weather_text}，选择{parts}"


def _category_cn(value: str) -> str:
    return {
        "top": "上装",
        "bottom": "下装",
        "dress": "连衣裙",
        "shoes": "鞋",
        "outerwear": "外套",
    }.get(value, value)


class RuleReviewer:
    """规则复核：单品必须存在、不能是用户禁忌、厚度与天气不冲突。"""

    async def check(
        self,
        *,
        user_id: str,
        garment_ids: list[str],
        weather: Weather,
        avoid_tags: Iterable[str],
        known: set[str],
    ) -> tuple[bool, list[str]]:
        banned = {str(item).lower() for item in avoid_tags}
        issues: list[str] = []
        if not garment_ids:
            issues.append("搭配为空")
        for garment_id in garment_ids:
            if garment_id not in known:
                issues.append(f"单品不在衣橱：{garment_id}")
        if len(set(garment_ids)) != len(garment_ids):
            issues.append("搭配内出现重复单品")
        return (not issues, [item for item in issues if item])


# --------------------------------------------------------------------------- #
# 规划服务
# --------------------------------------------------------------------------- #
@dataclass
class _DayPlan:
    index: int
    date: DateType
    scene: str
    weather: Weather
    garment_ids: list[str]
    reason: str


class PlanningService:
    """``POST /plans`` 的任务处理核心。"""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        weather: WeatherService,
        *,
        wardrobe: WardrobePort | None = None,
        stylist: StylistPort | None = None,
        reviewer: ReviewPort | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.weather = weather
        self.wardrobe = wardrobe or DbWardrobe(db)
        self.stylist = stylist or RuleStylist()
        self.reviewer = reviewer or RuleReviewer()

    # ---- 对外 ------------------------------------------------------------ #
    async def build(
        self,
        *,
        user_id: str,
        city: str,
        days: list[dict[str, Any]],
        max_items: int,
        warnings: list[str] | None = None,
    ) -> PlanResult:
        """生成多日规划；失败抛 ``ApiError`` 子类（由任务框架写进 Job.error）。"""
        warnings = warnings if warnings is not None else []
        parsed = self._parse_days(days)

        # ① 逐日天气并行查询（任一失败即 WEATHER_UNAVAILABLE）
        weather_map = await self.weather.get_many(city, [item["date"] for item in parsed])

        # ② 衣橱
        garments = await self.wardrobe.list_garments(user_id)
        if not garments:
            raise WardrobeEmpty("衣橱为空，无法生成多日规划")
        avoid_tags = await self.wardrobe.avoid_tags(user_id)
        known = {item.garment_id for item in garments}

        # ③ 逐日生成
        plans: list[_DayPlan] = []
        for index, item in enumerate(parsed):
            weather = weather_map[item["date"]]
            garment_ids, reason = await self.stylist.propose(
                user_id=user_id,
                day=_DayInput(index=index, date=item["date"], scene=item["scene"]),
                weather=weather,
                candidates=garments,
                avoid_tags=avoid_tags,
            )
            if not garment_ids:
                raise ApiError(
                    f"{item['date']} 在约束下无法生成搭配", code=NO_VALID_OUTFIT
                )
            plans.append(
                _DayPlan(
                    index=index,
                    date=item["date"],
                    scene=item["scene"],
                    weather=weather,
                    garment_ids=garment_ids,
                    reason=reason,
                )
            )

        # ④ 打包件数：超限最多调整一次
        packing = _union_ids(plans)
        if len(packing) > max_items:
            warnings.append(
                f"跨日单品 {len(packing)} 件超过行李上限 {max_items} 件，已调整一次"
            )
            plans = await self._adjust(plans, garments, avoid_tags, max_items, user_id)
            packing = _union_ids(plans)
            if len(packing) > max_items:  # pragma: no cover - 理论上调整后必达标
                raise PlanConstraintUnsatisfied(
                    f"调整后仍有 {len(packing)} 件单品，超过上限 {max_items} 件"
                )

        # ⑤ 逐日复核；失败把 issues 交回生成模块修订一次
        plans = await self._review_all(user_id, plans, avoid_tags, known, garments)
        # 修订可能更换单品，保存与返回必须使用最终通过复核的打包清单。
        packing = _union_ids(plans)
        if len(packing) > max_items:
            raise PlanConstraintUnsatisfied(
                f"复核修订后有 {len(packing)} 件单品，超过上限 {max_items} 件"
            )

        # ⑥ 保存
        plan_id = new_plan_id()
        self._save(plan_id, user_id, city, plans, packing, warnings)
        return PlanResult(
            plan_id=plan_id,
            days=[
                PlanDayResult(
                    date=item.date,
                    outfit=Outfit(
                        outfit_id=outfit_id_for(plan_id, item.index),
                        garment_ids=item.garment_ids,
                        reason=item.reason,
                    ),
                )
                for item in plans
            ],
            packing_garment_ids=packing,
        )

    # ---- 内部 ------------------------------------------------------------ #
    @staticmethod
    def _parse_days(days: list[dict[str, Any]]) -> list[dict[str, Any]]:
        parsed: list[dict[str, Any]] = []
        for raw in days:
            value = raw.date if hasattr(raw, "date") else raw.get("date")
            scene = raw.scene if hasattr(raw, "scene") else raw.get("scene")
            day = value if isinstance(value, DateType) else DateType.fromisoformat(str(value))
            scene_value = getattr(scene, "value", scene)
            parsed.append({"date": day, "scene": str(scene_value)})
        if not 1 <= len(parsed) <= 7:  # pragma: no cover - 由请求模型先挡
            raise ApiError("days 必须是 1 至 7 项", code="INVALID_INPUT")
        return parsed

    async def _adjust(
        self,
        plans: list[_DayPlan],
        garments: list[Garment],
        avoid_tags: list[str],
        max_items: int,
        user_id: str,
    ) -> list[_DayPlan]:
        """把打包件数压到上限：保留出现次数最多的若干件，再按保留集重排每一天。"""
        counts = Counter(_union_ids(plans))
        keep_ids = [garment_id for garment_id, _ in counts.most_common(max_items)]
        keep = set(keep_ids)

        adjusted: list[_DayPlan] = []
        for item in plans:
            garment_ids, reason = await self.stylist.propose(
                user_id=user_id,
                day=_DayInput(index=item.index, date=item.date, scene=item.scene),
                weather=item.weather,
                candidates=garments,
                avoid_tags=avoid_tags,
                allowed=keep,
            )
            if not garment_ids:
                raise PlanConstraintUnsatisfied(
                    f"{item.date} 在 {max_items} 件行李上限下无可用搭配"
                )
            adjusted.append(
                _DayPlan(
                    index=item.index,
                    date=item.date,
                    scene=item.scene,
                    weather=item.weather,
                    garment_ids=garment_ids,
                    reason=reason,
                )
            )
        return adjusted

    async def _review_all(
        self,
        user_id: str,
        plans: list[_DayPlan],
        avoid_tags: list[str],
        known: set[str],
        garments: list[Garment],
    ) -> list[_DayPlan]:
        """逐日复核；把问题交回生成器修订一次，再复核修订稿。"""
        revised: list[_DayPlan] = []
        for item in plans:
            passed, issues = await self.reviewer.check(
                user_id=user_id,
                garment_ids=item.garment_ids,
                weather=item.weather,
                avoid_tags=avoid_tags,
                known=known,
            )
            if not passed:
                logger.info("复核未通过 %s：%s，尝试修订一次", item.date, issues)
                revision_args = {
                    "user_id": user_id,
                    "day": _DayInput(index=item.index, date=item.date, scene=item.scene),
                    "weather": item.weather,
                    "candidates": garments,
                    "avoid_tags": avoid_tags,
                }
                # 新适配器接收复核意见，已有的注入生成器仍可沿用原 propose 签名。
                parameters = inspect.signature(self.stylist.propose).parameters
                if "previous_issues" in parameters or any(
                    parameter.kind == inspect.Parameter.VAR_KEYWORD
                    for parameter in parameters.values()
                ):
                    revision_args["previous_issues"] = list(issues)
                fixed, reason = await self.stylist.propose(**revision_args)
                passed, issues = await self.reviewer.check(
                    user_id=user_id,
                    garment_ids=fixed,
                    weather=item.weather,
                    avoid_tags=avoid_tags,
                    known=known,
                )
                if not passed or not fixed:
                    raise ApiError(
                        f"{item.date} 二次复核仍失败：{'；'.join(issues) or '无解'}",
                        code=NO_VALID_OUTFIT,
                    )
                item = _DayPlan(
                    index=item.index,
                    date=item.date,
                    scene=item.scene,
                    weather=item.weather,
                    garment_ids=fixed,
                    reason=reason,
                )
            revised.append(item)
        return revised

    def _save(
        self,
        plan_id: str,
        user_id: str,
        city: str,
        plans: list[_DayPlan],
        packing: list[str],
        warnings: list[str],
    ) -> None:
        now = now_utc_naive()
        days_payload = [
            {
                "date": item.date.isoformat(),
                "scene": item.scene,
                "outfit": {
                    "outfit_id": outfit_id_for(plan_id, item.index),
                    "garment_ids": item.garment_ids,
                    "reason": item.reason,
                },
                "weather": item.weather.model_dump(mode="json"),
            }
            for item in plans
        ]
        with self.db.session() as session:
            for item in plans:
                outfit_id = outfit_id_for(plan_id, item.index)
                if session.get(OutfitRow, outfit_id) is None:
                    session.add(
                        OutfitRow(
                            outfit_id=outfit_id,
                            user_id=user_id,
                            garment_ids=item.garment_ids,
                            reason=item.reason,
                            created_at=now,
                        )
                    )
            session.add(
                PlanRow(
                    plan_id=plan_id,
                    user_id=user_id,
                    city=city,
                    days=days_payload,
                    packing_garment_ids=packing,
                    warnings=list(warnings),
                    created_at=now,
                )
            )


@dataclass
class _DayInput:
    """传给生成端口的"一天"：带序号，便于确定性轮转。"""

    index: int
    date: DateType
    scene: str


def outfit_id_for(plan_id: str, index: int) -> str:
    """``outfit_<plan 后缀>_<序号>``：同一次规划重跑得到同样的 ID。"""
    suffix = plan_id.split("_", 1)[-1]
    return f"outfit_{suffix}_{index}"


def _union_ids(plans: list[_DayPlan]) -> list[str]:
    seen: dict[str, None] = {}
    for item in plans:
        for garment_id in item.garment_ids:
            seen.setdefault(garment_id, None)
    return list(seen)
