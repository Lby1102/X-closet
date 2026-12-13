from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from app.integration.model_gateway import ModelGateway, ModelGatewayError, parse_json_text
from app.tangruibin.schemas import ChatMessage, CompressedContext, Scene


SCENES = {
    "通勤": Scene.commute.value,
    "上班": Scene.commute.value,
    "工作": Scene.business.value,
    "商务": Scene.business.value,
    "休闲": Scene.casual.value,
    "约会": Scene.casual.value,
    "casual": Scene.casual.value,
    "business": Scene.business.value,
    "commute": Scene.commute.value,
}
PREFERENCES = ("简约", "休闲", "正式", "通勤", "显瘦", "舒适", "优雅", "运动", "复古", "宽松", "低调", "亮色")
CONSTRAINTS = ("不要", "别", "避免", "不穿", "禁忌", "过敏", "不能", "不喜欢")


def compress(messages: list[ChatMessage] | list[dict], fallback_scene: str | None = None) -> CompressedContext:
    """Compress recent text only; image/weather/garment IDs stay in typed fields."""
    normalized = [m if isinstance(m, ChatMessage) else ChatMessage.model_validate(m) for m in messages]
    # Recent user messages carry current intent; keep enough dialogue for corrections.
    recent = normalized[-20:]
    user_text = "\n".join(m.text for m in recent if m.role.value == "user")
    all_text = user_text
    scene = fallback_scene
    for message in reversed(recent):
        if message.role.value != "user":
            continue
        mentions = [(match.start(), value) for token, value in SCENES.items()
                    for match in re.finditer(re.escape(token), message.text, re.IGNORECASE)]
        if mentions:
            scene = max(mentions, key=lambda item: item[0])[1]
            break
    prefs = list(dict.fromkeys(tag for tag in PREFERENCES if tag.lower() in all_text.lower()))
    constraints = []
    for line in user_text.splitlines():
        if any(marker in line for marker in CONSTRAINTS):
            cleaned = re.sub(r"\s+", " ", line).strip()
            if cleaned and cleaned not in constraints:
                constraints.append(cleaned[:180])
    summary = "；".join(re.sub(r"\s+", " ", m.text).strip()[:180] for m in recent[-6:])
    return CompressedContext(scene=scene, preferences=prefs, constraints=constraints, summary=summary[:900])


_CONTEXT_PROMPT = """压缩最近对话用于服装推荐。只返回 JSON 对象：
{"scene":"commute|casual|business|null","preferences":["..."],"constraints":["..."],"summary":"..."}。
保留用户明确表达的禁忌或限制，summary 简洁，不要加入对话中不存在的衣物 ID 或外部 URL。
"""


class ModelContextCompressor:
    """Async text-model context compressor with the sync rule port preserved."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    async def compress(
        self,
        messages: list[ChatMessage] | list[dict],
        fallback_scene: str | None = None,
        *,
        explicit_constraints: Sequence[str] = (),
    ) -> CompressedContext:
        normalized = [
            m if isinstance(m, ChatMessage) else ChatMessage.model_validate(m)
            for m in messages
        ]
        rule_context = compress(normalized, fallback_scene)
        all_messages = [
            {
                "role": message.role.value,
                "text": message.text[:2400],
            }
            for message in normalized
        ]
        payload = {
            "messages": all_messages,
            "fallback_scene": fallback_scene,
            "explicit_constraints": [
                *rule_context.constraints,
                *[str(item) for item in explicit_constraints if str(item).strip()],
            ],
        }
        prompt = f"{_CONTEXT_PROMPT}\n输入：{json.dumps(payload, ensure_ascii=False)}"
        complete_json = getattr(self.gateway, "complete_json", None)
        if callable(complete_json):
            raw = await complete_json(prompt)
        else:
            complete = getattr(self.gateway, "complete", None)
            if not callable(complete):
                raise TypeError("gateway must provide complete_json or complete")
            raw = await complete(prompt, json_mode=True)
        data = parse_json_text(raw)
        try:
            result = CompressedContext.model_validate(data)
        except Exception:
            raise ModelGatewayError(
                "模型上下文结果不符合 CompressedContext",
                code="MODEL_RESPONSE_INVALID",
                retryable=False,
            ) from None

        merged: list[str] = []
        for item in [*result.constraints, *explicit_constraints]:
            text = str(item).strip()
            if text and text not in merged:
                merged.append(text[:180])
        return result.model_copy(update={"constraints": merged})


async def compress_with_model(
    messages: list[ChatMessage] | list[dict],
    gateway: ModelGateway,
    fallback_scene: str | None = None,
    *,
    explicit_constraints: Sequence[str] = (),
) -> CompressedContext:
    """Async model variant of :func:`compress` for direct port injection."""
    return await ModelContextCompressor(gateway).compress(
        messages,
        fallback_scene,
        explicit_constraints=explicit_constraints,
    )


compress_async = compress_with_model


def build_model_context_compressor(
    settings: Any,
    *,
    gateway: ModelGateway | None = None,
    transport: Any = None,
) -> ModelContextCompressor:
    """Construct the text compressor from ``Settings.text_*``."""
    active = gateway or ModelGateway.from_settings(settings, "text", transport=transport)
    return ModelContextCompressor(active)
