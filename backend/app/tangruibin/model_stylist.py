"""Vision-language recommendation adapter for Tang Ruibin's stylist port."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from app.integration.model_gateway import (
    ModelGateway,
    ModelGatewayError,
    image_data_url,
    parse_json_text,
)
from app.shared.models import Garment, RecommendationDraft

__all__ = ["ModelStylist", "build_model_stylist"]


_STYLIST_PROMPT = """你是衣橱搭配助手。只根据下面已确认的用户衣橱单品生成搭配草案。
输出必须是 JSON 对象，格式为 {"outfits":[{"garment_ids":["..."],"reason":"..."}]}。
每个 garment_id 必须来自 confirmed_garment_ids，最多生成两套。不要创建新 ID，不要使用外部 URL，
不要把参考图或趋势图当作衣橱单品。结合天气、场景、偏好和禁忌给出简短 reason。
"""


def _is_http_url(value: Any) -> bool:
    try:
        parts = urlsplit(str(value))
        return parts.scheme in {"http", "https"} and bool(parts.hostname)
    except ValueError:
        return False


def _is_allowed_photo_url(value: Any, allow_external_urls: bool) -> bool:
    text = str(value).strip()
    if not text:
        return False
    if text.startswith("/"):
        return True
    return allow_external_urls and _is_http_url(text)


class ModelStylist:
    """Generate and validate model-backed recommendation drafts.

    The service layer supplies the confirmed wardrobe. This adapter only sends
    authorized image bytes obtained through ``images.get/content`` and rejects
    every model garment ID outside that wardrobe.
    """

    def __init__(
        self,
        gateway: ModelGateway,
        *,
        images: Any = None,
        max_image_count: int = 24,
        allow_external_urls: bool = False,
    ) -> None:
        self.gateway = gateway
        self.images = images
        self.max_image_count = max(0, int(max_image_count))
        self.allow_external_urls = allow_external_urls

    async def propose(
        self,
        context: Mapping[str, Any],
        previous_issues: list[dict] | None = None,
    ) -> RecommendationDraft:
        user_id = str(context.get("user_id") or "").strip()
        if not user_id:
            raise ValueError("model stylist requires context.user_id")

        garments = [self._garment(item) for item in context.get("garments", ())]
        confirmed_ids = {str(item.garment_id) for item in garments}
        configured_ids = context.get("allowed_garment_ids")
        if configured_ids is not None:
            confirmed_ids &= {str(item) for item in configured_ids}
            garments = [item for item in garments if str(item.garment_id) in confirmed_ids]
        if not confirmed_ids:
            raise ModelGatewayError("没有可供模型使用的已确认单品", code="WARDROBE_EMPTY", retryable=False)

        recent_image_ids = await self._recent_image_ids(context, user_id)
        image_parts, image_labels = await self._authorized_images(
            user_id,
            garments,
            context.get("reference_image_id"),
            recent_image_ids,
        )
        prompt = self._prompt(
            context,
            garments,
            confirmed_ids,
            previous_issues,
            image_labels,
            allow_external_urls=self.allow_external_urls,
        )
        raw = await self._complete_json(prompt, image_parts)
        draft = self._parse_draft(raw)
        self._validate_ids(draft, confirmed_ids)
        return draft

    async def _complete_json(self, prompt: str, images: Sequence[str]) -> str:
        complete_json = getattr(self.gateway, "complete_json", None)
        if callable(complete_json):
            return await complete_json(prompt, images=images)
        complete = getattr(self.gateway, "complete", None)
        if callable(complete):
            return await complete(prompt, images=images, json_mode=True)
        raise TypeError("gateway must provide complete or complete_json")

    @staticmethod
    def _garment(value: Any) -> Garment:
        if isinstance(value, Garment):
            return value
        if hasattr(value, "model_dump"):
            value = value.model_dump()
        return Garment.model_validate(value)

    @staticmethod
    def _prompt(
        context: Mapping[str, Any],
        garments: Sequence[Garment],
        confirmed_ids: set[str],
        previous_issues: list[dict] | None,
        image_labels: Sequence[str],
        *,
        allow_external_urls: bool,
    ) -> str:
        request = context.get("request")
        weather = context.get("weather")
        profile = context.get("profile")
        compressed = context.get("compressed")
        payload = {
            "confirmed_garments": [item.model_dump(mode="json") for item in garments],
            "confirmed_garment_ids": sorted(confirmed_ids),
            "scene": getattr(request, "scene", None) or context.get("scene"),
            "request": getattr(request, "request", None),
            "weather": weather.model_dump(mode="json") if hasattr(weather, "model_dump") else weather,
            "profile": profile.model_dump(mode="json") if hasattr(profile, "model_dump") else profile,
            "compressed_context": compressed.model_dump(mode="json") if hasattr(compressed, "model_dump") else compressed,
            "trends": [
                {
                    "summary": getattr(item, "summary", None),
                    "tags": getattr(item, "tags", []),
                    "style": getattr(item, "style", None),
                    "season": getattr(item, "season", None),
                    "scene": getattr(item, "scene", None),
                }
                if not isinstance(item, Mapping)
                else {key: item.get(key) for key in ("summary", "tags", "style", "season", "scene") if key in item}
                for item in context.get("trends", ())
            ],
            "reference_image_attached": bool(context.get("reference_image_id")),
            "recent_photo_urls": [
                str(value) for value in context.get("inspiration_image_urls", ())
                if _is_allowed_photo_url(value, allow_external_urls)
            ],
            "image_labels": list(image_labels),
            "previous_issues": previous_issues or [],
        }
        return f"{_STYLIST_PROMPT}\n输入：{json.dumps(payload, ensure_ascii=False, default=str)}"

    async def _recent_image_ids(self, context: Mapping[str, Any], user_id: str) -> list[str]:
        values = context.get("recent_image_ids")
        if values is None:
            profile = context.get("profile")
            values = profile.get("inspiration_image_ids") if isinstance(profile, Mapping) else None
        if values:
            return [str(value).strip() for value in values if str(value).strip()][:3]
        urls = context.get("inspiration_image_urls") or ()
        if self.images is None:
            return []
        resolver = getattr(self.images, "find_by_url", None)
        if callable(resolver):
            image_ids: list[str] = []
            for url in list(urls)[:3]:
                image = await resolver(user_id, str(url))
                if image is not None:
                    image_ids.append(str(getattr(image, "image_id", image)))
            return image_ids

        # ImageService currently exposes get/content, so resolve local media URLs
        # through their final path segment and let get enforce user ownership.
        image_ids: list[str] = []
        for url in list(urls)[:3]:
            text = str(url).strip()
            if not text.startswith("/"):
                continue
            image_id = PurePosixPath(text.split("?", 1)[0]).stem
            if not image_id:
                continue
            try:
                await self.images.get(user_id, image_id)
            except Exception:
                continue
            image_ids.append(image_id)
        return image_ids

    async def _authorized_images(
        self,
        user_id: str,
        garments: Sequence[Garment],
        reference_image_id: Any,
        recent_image_ids: Sequence[str],
    ) -> tuple[list[str], list[str]]:
        if self.images is None:
            return [], []
        image_ids: list[tuple[str, str]] = []
        seen: set[str] = set()
        for garment in garments:
            image_id = str(garment.image_id)
            if image_id not in seen:
                seen.add(image_id)
                image_ids.append((f"garment:{garment.garment_id}", image_id))
        reference = str(reference_image_id or "").strip()
        if reference and reference not in seen:
            image_ids.append(("reference", reference))
            seen.add(reference)
        for image_id in recent_image_ids:
            value = str(image_id).strip()
            if value and value not in seen:
                image_ids.append(("recent", value))
                seen.add(value)
        image_parts: list[str] = []
        labels: list[str] = []
        priority = [item for item in image_ids if item[0] in {"reference", "recent"}]
        candidate = [item for item in image_ids if item[0].startswith("garment:")]
        selected = (priority + candidate)[: self.max_image_count]
        for label, image_id in selected:
            image = await self.images.get(user_id, image_id)
            content = await self.images.content(user_id, image_id)
            image_parts.append(image_data_url(content, getattr(image, "media_type", None)))
            labels.append(label)
        return image_parts, labels

    @staticmethod
    def _parse_draft(raw: str) -> RecommendationDraft:
        data = parse_json_text(raw)
        try:
            return RecommendationDraft.model_validate(data)
        except Exception:
            raise ModelGatewayError(
                "模型推荐结果不符合 RecommendationDraft",
                code="MODEL_RESPONSE_INVALID",
                retryable=False,
            ) from None

    @staticmethod
    def _validate_ids(draft: RecommendationDraft, confirmed_ids: set[str]) -> None:
        for outfit in draft.outfits:
            unknown = [str(item) for item in outfit.garment_ids if str(item) not in confirmed_ids]
            if unknown:
                raise ModelGatewayError(
                    "模型推荐包含未确认的衣橱单品",
                    code="MODEL_RESPONSE_INVALID",
                    retryable=False,
                )

def build_model_stylist(
    settings: Any,
    *,
    images: Any = None,
    gateway: ModelGateway | None = None,
    transport: Any = None,
    allow_external_urls: bool = False,
) -> ModelStylist:
    """Construct the vision stylist from ``Settings.vision_*``."""
    active = gateway or ModelGateway.from_settings(settings, "vision", transport=transport)
    return ModelStylist(active, images=images, allow_external_urls=allow_external_urls)
