"""意图路由（02 · ``POST /assistant/route``）。

05 要求：用模型 API 判断意图，Pydantic 校验 ``action`` 和 ``arguments``，Python
规则检查必填项并组织补问。前端据此调用目标接口，缺少必填条件时返回 ``clarify``
和补问文本。

实现策略：
    1. 优先调用文本模型分类并从句子里抽取参数（city / date / scene / outfit_id）；
    2. 未配置密钥、调用失败或返回无法解析时，回退到关键词规则——**并且同时用
       :mod:`app.hezisen.nlu` 从中文句子里抽取城市/日期/场景**，避免离线时明明
       说清了条件仍被反复追问（这是本机演示与评审环境的主要短板）；
    3. 无论走哪条路，都用同一套「必填项检查 + 补问文案」收敛输出，保证 02 的
       返回结构稳定。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ValidationError
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import Settings
from app.hezisen import nlu
from app.hezisen.llm import chat_text, extract_json_object
from app.shared.models import (
    AssistantAction,
    AssistantContext,
    AssistantRouteRequest,
    AssistantRouteResponse,
    RecommendationCreateRequest, PlanCreateRequest, TryOnCreateRequest,
)

__all__ = [
    "route",
    "classify",
    "keyword_action",
    "missing_fields_for",
    "question_for",
]

logger = logging.getLogger(__name__)

#: 多日规划没提行李件数时的默认值（短途常见量，避免为一个默认值反复补问）。
_DEFAULT_MAX_ITEMS = 5

#: 关键词回退规则。命中位置最靠前的优先（同位置取更长的词），因此
#: 「面试穿什么」会判成 *推荐* 而不是被「试穿」误伤。
_KEYWORDS: tuple[tuple[str, AssistantAction], ...] = (
    ("试穿", AssistantAction.tryon),
    ("规划", AssistantAction.plan),
    ("行程", AssistantAction.plan),
    ("出差", AssistantAction.plan),
    ("旅行", AssistantAction.plan),
    ("推荐", AssistantAction.recommend),
    ("穿什么", AssistantAction.recommend),
    ("穿啥", AssistantAction.recommend),
    ("怎么穿", AssistantAction.recommend),
    ("搭配", AssistantAction.recommend),
    ("穿搭", AssistantAction.recommend),
    ("面试", AssistantAction.recommend),
    ("见客户", AssistantAction.recommend),
    ("开会", AssistantAction.recommend),
    ("上班", AssistantAction.recommend),
    ("逛街", AssistantAction.recommend),
    ("约会", AssistantAction.recommend),
    ("衣橱", AssistantAction.wardrobe),
    ("入库", AssistantAction.wardrobe),
    ("录入", AssistantAction.wardrobe),
)

_LABELS: dict[str, str] = {
    "city": "城市",
    "date": "日期",
    "scene": "场景",
    "outfit_id": "想试穿哪套搭配",
    "person_image_id": "你的照片",
    "garment_id": "想试穿的单品",
    "days": "每天的日期和穿搭场景",
    "max_items": "行李件数上限",
}

#: 发给模型的系统提示：只允许输出 JSON，便于 Pydantic 校验。
_SYSTEM_PROMPT = """你是 X Closet 的意图路由器。判断用户一句话属于哪个动作，并从句子里抽取参数。
只输出一个 JSON 对象，不要有任何额外文字、解释或 markdown 代码块：
{"action": "<wardrobe|recommend|tryon|plan|clarify>", "arguments": {...}}

action 取值：
- wardrobe：录入或管理衣橱衣物（拍照识别、入库、改标签、查看衣橱）
- recommend：按场景/天气/参考图要搭配推荐
- tryon：虚拟试穿某套搭配
- plan：多日穿搭规划（出差、旅行、行程）
- clarify：无法判断意图，或信息不足以归入以上任何一类

arguments 抽取规则（拿不到的字段就不填）：
- city：城市名（recommend / plan 需要）
- date：日期，统一 YYYY-MM-DD；相对时间（今天/明天/下周一）尽量换算
- scene：commute / casual / business 之一（recommend 需要）
- outfit_id、person_image_id、garment_id：试穿所需的已保存搭配、已上传人像和上衣 ID
- days：规划日期和场景数组 [{"date":"YYYY-MM-DD","scene":"commute|casual|business"}]，max_items：行李件数上限
- reference_image_id、request 等：有就填，没有不填

无法确定动作时 action 填 clarify，arguments 留空。"""


#: 模型返回结构（Pydantic 校验 action / arguments）
class _Prediction(BaseModel):
    action: AssistantAction
    arguments: dict[str, Any] = {}


Classifier = Callable[
    [str, AssistantContext | None], Awaitable[tuple[AssistantAction, dict[str, Any]]]
]


def keyword_action(text: str) -> AssistantAction:
    """关键词规则分类。模型不可用时的回退，也用于校验模型结果是否离谱。

    取**最靠前**命中的关键词；同一位置取更长的词。这样「面试穿什么」（推荐）
    不会被「试穿」当成试穿，「规划出差的穿搭」也会正确落到多日规划。
    """
    lowered = str(text or "").casefold()
    best: tuple[int, int, AssistantAction] | None = None
    for keyword, candidate in _KEYWORDS:
        index = lowered.find(keyword)
        if index < 0:
            continue
        rank = (index, -len(keyword), candidate)
        if best is None or (rank[0], rank[1]) < (best[0], best[1]):
            best = rank
    return best[2] if best is not None else AssistantAction.clarify


def _parse_prediction(raw: str) -> _Prediction:
    return _Prediction.model_validate_json(extract_json_object(raw))


def _build_user_prompt(text: str, context: AssistantContext | None) -> str:
    parts = [f"当前日期（Asia/Shanghai）：{datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()}", f"用户输入：{text}"]
    if context is not None:
        ctx_dump = context.model_dump(exclude_none=True)
        if ctx_dump:
            parts.append("已知上下文：" + json.dumps(ctx_dump, ensure_ascii=False))
    parts.append("请输出 JSON。")
    return "\n".join(parts)


async def classify(
    text: str,
    context: AssistantContext | None,
    settings: Settings,
) -> tuple[AssistantAction, dict[str, Any]]:
    """模型分类 + 参数抽取；任何失败都回退关键词规则，不把 500 抛给前端。

    规则兜底也会把句子里的城市/日期/场景抽出来（``app.hezisen.nlu``），
    因此「明天上海通勤穿什么」在**没有模型密钥**的机器上同样能直接出发推荐，
    而不是被追问「请问城市、日期、场景是？」。
    """
    rule_args = nlu.extract_arguments(text)

    if settings.route_keyword_only or not settings.text_api_key:
        return keyword_action(text), rule_args

    try:
        raw = await chat_text(
            settings,
            system=_SYSTEM_PROMPT,
            user=_build_user_prompt(text, context),
        )
        prediction = _parse_prediction(raw)
    except Exception as exc:  # noqa: BLE001 - 模型侧任何异常都回退
        logger.info("意图路由模型调用失败，回退关键词规则：%s", exc)
        return keyword_action(text), rule_args

    # 模型说看不懂，但关键词能命中 → 信任更稳的关键词
    if prediction.action is AssistantAction.clarify:
        fallback = keyword_action(text)
        if fallback is not AssistantAction.clarify:
            return fallback, rule_args
    model_args = dict(prediction.arguments or {})
    # 模型漏抽的参数用规则补上；模型给出的值优先。
    for key, value in rule_args.items():
        if model_args.get(key) in (None, ""):
            model_args[key] = value
    return prediction.action, model_args


def _merged_context(
    model_args: dict[str, Any], explicit: AssistantContext | None
) -> dict[str, Any]:
    """合并「模型从文本抽取的参数」与「前端显式传入的 context」，显式优先。"""
    merged: dict[str, Any] = {}
    if explicit is not None:
        merged.update(explicit.model_dump(exclude_none=True))
    for key in ("city", "date", "scene", "outfit_id", "days", "max_items", "person_image_id", "garment_id", "reference_image_id", "request"):
        value = model_args.get(key)
        if value not in (None, "") and key not in merged:
            merged[key] = value
    return merged


def missing_fields_for(action: AssistantAction, ctx: dict[str, Any]) -> list[str]:
    """按 02 的目标接口必填项，列出还缺哪些字段。"""

    def has(key: str) -> bool:
        return ctx.get(key) not in (None, "")

    missing: list[str] = []
    if action in (AssistantAction.recommend, AssistantAction.plan):
        if not has("city"):
            missing.append("city")
        if not has("date"):
            missing.append("date")
        if action is AssistantAction.recommend and not has("scene"):
            missing.append("scene")
    if action is AssistantAction.tryon and not has("outfit_id"):
        missing.append("outfit_id")
    return missing


def question_for(
    action: AssistantAction,
    missing: list[str],
    known: dict[str, Any] | None = None,
) -> str:
    """生成补问文案（02：question 为 null 表示无需补问）。

    只问还缺的字段；已经说清的部分先复述一遍，避免「明明说了还被追问」。
    """
    if missing:
        labels = "、".join(_LABELS.get(item, item) for item in missing)
        if known:
            filled = [
                _LABELS.get(key, key)
                for key, value in known.items()
                if value not in (None, "") and key in _LABELS and key not in missing
            ]
            if filled:
                return f"已记下{'、'.join(filled)}，请再告诉我{labels}。"
        return f"请问{labels}是？"
    return "你想让我做什么：看衣橱、推荐搭配、试穿，还是做多日规划？"


def _consecutive_days(
    start: Any, scene: Any, duration: Any, *, limit: int = 7
) -> list[dict[str, str]]:
    """把「起始日期 + 场景 + 时长」铺成 ``days`` 数组（02：1 至 7 项）。"""
    try:
        first = datetime.fromisoformat(str(start)).date()
    except ValueError:
        return [{"date": str(start), "scene": str(scene)}]
    try:
        count = int(duration) if duration is not None else 1
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(count, limit))
    return [
        {"date": (first + timedelta(days=offset)).isoformat(), "scene": str(scene)}
        for offset in range(count)
    ]


async def route(
    payload: AssistantRouteRequest,
    settings: Settings,
    *,
    classifier: Classifier | None = None,
) -> AssistantRouteResponse:
    """路由主函数。``classifier`` 可注入，便于单测替换模型。"""
    cls = classifier or classify
    action, model_args = await cls(payload.text, payload.context, settings)
    ctx = _merged_context(model_args, payload.context)
    # 规则兜底：注入的分类器或模型没给出的参数，再用中文句式抽一次。
    for key, value in nlu.extract_arguments(payload.text).items():
        if ctx.get(key) in (None, ""):
            ctx[key] = value

    # 用户把城市、日期、场景都说全了、却没说做什么 → 当成「要推荐」，不再追问一次。
    if action is AssistantAction.clarify and all(
        ctx.get(key) not in (None, "") for key in ("city", "date", "scene")
    ):
        action = AssistantAction.recommend

    # 补问文案里只复述用户／模型真的说过的字段，不把默认值算成「已记下」。
    known_fields = dict(ctx)
    duration_days = ctx.pop("duration_days", None)
    if action is AssistantAction.plan and duration_days and not ctx.get("date"):
        # 「去杭州出差三天」没说哪天出发：从今天开始算，不为此再问一轮。
        ctx["date"] = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    missing = missing_fields_for(action, ctx)
    if action is AssistantAction.plan:
        if ctx.get("days"):
            missing = [key for key in missing if key != "date"]
        elif ctx.get("date") and ctx.get("scene"):
            # 「去杭州出差三天」：按抽到的时长铺成连续几天，同场景。
            ctx["days"] = _consecutive_days(ctx["date"], ctx["scene"], duration_days)
        # 件数上限是「软偏好」：用户没提就按常规短途默认 5 件，不为了一个默认值补问。
        if "max_items" not in ctx:
            ctx["max_items"] = _DEFAULT_MAX_ITEMS
    target = {
        AssistantAction.recommend: RecommendationCreateRequest,
        AssistantAction.plan: PlanCreateRequest,
        AssistantAction.tryon: TryOnCreateRequest,
    }.get(action)
    if target is not None:
        request_fields = {key: value for key, value in ctx.items() if key in target.model_fields}
        try:
            target.model_validate(request_fields)
        except ValidationError as exc:
            missing.extend(str(item["loc"][0]) for item in exc.errors() if item["loc"])
            missing = list(dict.fromkeys(missing))
    # 「日期」与「每天的日期和场景」是同一件事，别在一条补问里问两遍。
    if "days" in missing and ({"date", "scene"} & set(missing)):
        missing = [key for key in missing if key != "days"]

    if action is AssistantAction.clarify or missing:
        return AssistantRouteResponse(
            action=AssistantAction.clarify,
            arguments={},
            missing_fields=missing,
            question=question_for(action, missing, known_fields),
        )

    arguments: dict[str, Any] = {"text": payload.text}
    arguments.update(ctx)
    # 模型抽取的其它参数（reference_image_id / request 等）一并带给目标接口；
    # ``duration_days`` 只在路由内部用来铺 days，不属于任何目标接口的字段。
    arguments.pop("duration_days", None)
    for key, value in model_args.items():
        if key not in arguments and key != "duration_days" and value not in (None, ""):
            arguments[key] = value
    return AssistantRouteResponse(
        action=action,
        arguments=arguments,
        missing_fields=[],
        question=None,
    )
