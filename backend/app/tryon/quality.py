"""Compare authorized images using the application's vision gateway."""
from __future__ import annotations

from typing import Any

from app.integration.model_gateway import (
    ModelGateway, ModelGatewayConfigError, ModelGatewayParseError, image_data_url, parse_json_text,
)
from .errors import TryonConfigurationError, TryonProviderError


class QualityInspector:
    def __init__(self, gateway: Any) -> None:
        if not callable(getattr(gateway, "complete_json", None)):
            raise TryonConfigurationError("真实试穿需要已配置的 vision ModelGateway.complete_json")
        self.gateway = gateway

    async def _check(self, prompt: str, *images: bytes) -> bool:
        raw = await self.gateway.complete_json(prompt, images=[image_data_url(image) for image in images])
        try:
            decision = parse_json_text(raw) if isinstance(raw, str) else raw
        except ModelGatewayParseError:
            decision = None
        if not isinstance(decision, dict) or type(decision.get("ok")) is not bool:
            raise TryonProviderError("视觉检查未返回有效的布尔判定；不重新生成", retryable=False)
        return decision["ok"]

    async def check_person(self, person: bytes) -> bool:
        return await self._check('检查第一张图是否为单人且上半身清晰可见、适合试穿。只返回 JSON {"ok": true|false}。', person)

    async def check_result(self, person: bytes, garment: bytes, generated: bytes) -> bool:
        return await self._check('第一张是人像，第二张是上衣，第三张是结果。检查第三张是否保留人物、正确穿上第二张上衣，且没有明显变形。只返回 JSON {"ok": true|false}。', person, garment, generated)


def build_inspector(settings: Any, gateway: Any = None) -> QualityInspector:
    try:
        return QualityInspector(gateway if gateway is not None else ModelGateway.from_settings(settings, "vision"))
    except ModelGatewayConfigError as exc:
        raise TryonConfigurationError(f"缺少或无效的 XCLOSET_VISION_API_KEY / BASE_URL / MODEL：{exc}") from None
