"""意图路由（02 · ``POST /assistant/route``）。

05 要求：用模型 API 判断意图，Pydantic 校验 ``action`` 和 ``arguments``，Python
规则检查必填项并组织补问。前端据此调用目标接口，缺少必填条件时返回 ``clarify``
和补问文本。

实现策略：
    1. 优先调用文本模型分类并从句子里抽取参数（city / date / scene / outfit_id）；
    2. 未配置密钥、调用失败或返回无法解析时，回退到关键词规则——保证演示与单测
       在离线环境也能跑通，且与骨架占位行为逐字一致；
    3. 无论走哪条路，都用同一套「必填项检查 + 补问文案」收敛输出，保证 02 的
       返回结构稳定。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ValidationError
from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.config import Settings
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

#: 关键词回退规则：顺序即优先级。与骨架占位实现保持一致，行为不漂移。
_KEYWORDS: tuple[tuple[str, AssistantAction], ...] = (
    ("试穿", AssistantAction.tryon),
    ("规划", AssistantAction.plan),
    ("行程", AssistantAction.plan),
    ("出差", AssistantAction.plan),
    ("旅行", AssistantAction.plan),
    ("推荐", AssistantAction.recommend),
    ("穿什么", AssistantAction.recommend),
    ("搭配", AssistantAction.recommend),
    ("衣橱", AssistantAction.wardrobe),
    ("入库", AssistantAction.wardrobe),
    ("录入", AssistantAction.wardrobe),
)

_LABELS: dict[str, str] = {
    "city": "城市",
    "date": "日期",
    "scene": "场景",
    "outfit_id": "想试穿哪套搭配",
    "person_image_id": "已上传的人像图片 ID",
    "garment_id": "想试穿的上衣 ID",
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
    """关键词规则分类。模型不可用时的回退，也用于校验模型结果是否离谱。"""
    for keyword, candidate in _KEYWORDS:
        if keyword in text:
            return candidate
    return AssistantAction.clarify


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
    """模型分类 + 参数抽取；任何失败都回退关键词规则，不把 500 抛给前端。"""
    if settings.route_keyword_only or not settings.text_api_key:
        return keyword_action(text), {}

    try:
        raw = await chat_text(
            settings,
            system=_SYSTEM_PROMPT,
            user=_build_user_prompt(text, context),
        )
        prediction = _parse_prediction(raw)
    except Exception as exc:  # noqa: BLE001 - 模型侧任何异常都回退
        logger.info("意图路由模型调用失败，回退关键词规则：%s", exc)
        return keyword_action(text), {}

    # 模型说看不懂，但关键词能命中 → 信任更稳的关键词
    if prediction.action is AssistantAction.clarify:
        fallback = keyword_action(text)
        if fallback is not AssistantAction.clarify:
            return fallback, {}
    return prediction.action, dict(prediction.arguments or {})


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


def question_for(action: AssistantAction, missing: list[str]) -> str:
    """生成补问文案（02：question 为 null 表示无需补问）。"""
    if missing:
        return "请问" + "、".join(_LABELS.get(m, m) for m in missing) + "是？"
    return "你想让我做什么：看衣橱、推荐搭配、试穿，还是做多日规划？"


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
    missing = missing_fields_for(action, ctx)

    if action is AssistantAction.plan and ctx.get("days"):
        missing = [key for key in missing if key != "date"]
    target = {
        AssistantAction.recommend: RecommendationCreateRequest,
        AssistantAction.plan: PlanCreateRequest,
        AssistantAction.tryon: TryOnCreateRequest,
    }.get(action)
    if action is AssistantAction.plan and "days" not in ctx and ctx.get("date") and ctx.get("scene"):
        ctx["days"] = [{"date": ctx["date"], "scene": ctx["scene"]}]
    if target is not None:
        request_fields = {key: value for key, value in ctx.items() if key in target.model_fields}
        try:
            target.model_validate(request_fields)
        except ValidationError as exc:
            missing.extend(str(item["loc"][0]) for item in exc.errors() if item["loc"])
            missing = list(dict.fromkeys(missing))

    if action is AssistantAction.clarify or missing:
        return AssistantRouteResponse(
            action=AssistantAction.clarify,
            arguments={},
            missing_fields=missing,
            question=question_for(action, missing),
        )

    arguments: dict[str, Any] = {"text": payload.text}
    arguments.update(ctx)
    # 模型抽取的其它参数（reference_image_id / request 等）一并带给目标接口
    for key, value in model_args.items():
        if key not in arguments and value not in (None, ""):
            arguments[key] = value
    return AssistantRouteResponse(
        action=action,
        arguments=arguments,
        missing_fields=[],
        question=None,
    )
