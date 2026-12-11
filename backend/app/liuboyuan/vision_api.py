"""OpenAI-compatible vision chat adapter for garment recognition."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import Mapping
from typing import Any

import httpx

from app.core.config import Settings

from .images import Image, InvalidImage, sniff_media_type
from .recognition import (
    CATEGORIES,
    WARMTH_LEVELS,
    HeuristicVisionAnalyzer,
    InvalidTags,
    RecognitionUpstreamError,
    VisionAnalyzer,
    normalize_tags,
)

__all__ = ["OpenAICompatibleVisionAnalyzer", "build_vision_analyzer"]

_PROMPT = (
    "Identify the main garment in the image. Return only a JSON object with these fields: "
    f"category (one of {', '.join(CATEGORIES)}), color (nonempty string), "
    "pattern (string or null), fit (string or null), "
    f"warmth (one of {', '.join(WARMTH_LEVELS)} or null), and style_tags (array of strings). "
    "Use null or an empty array for unknown optional values. Do not add other fields."
)
_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.IGNORECASE | re.DOTALL)


class OpenAICompatibleVisionAnalyzer:
    """Send previously authorized image bytes; never fetch or forward an image URL."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        if not settings.vision_enabled:
            raise ValueError("视觉模型未配置，请设置 XCLOSET_VISION_API_KEY、XCLOSET_VISION_BASE_URL 和 XCLOSET_VISION_MODEL")
        self._api_key = settings.vision_api_key
        self._endpoint = f"{settings.vision_base_url.rstrip('/')}/chat/completions"
        self._model = settings.vision_model
        self._timeout = settings.vision_timeout
        self._transport = transport

    async def analyze_garment(self, image: Image, content: bytes) -> Mapping[str, Any]:
        media_type = sniff_media_type(content)
        if media_type is None:
            raise InvalidImage("图片无法识别：仅支持 JPEG 或 PNG")

        encoded = base64.b64encode(content).decode("ascii")
        payload = {
            "model": self._model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                        },
                    ],
                }
            ],
        }

        try:
            # HTTPX has per-stage limits; the outer deadline caps the entire call.
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout,
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    response = await client.post(
                        self._endpoint,
                        headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                        json=payload,
                    )
            response.raise_for_status()
        except (TimeoutError, httpx.TimeoutException):
            message = "视觉模型请求超时"
        except httpx.HTTPStatusError as exc:
            message = f"视觉模型请求失败（HTTP {exc.response.status_code}）"
        except (httpx.HTTPError, httpx.InvalidURL):
            message = "视觉模型连接失败"
        else:
            try:
                text = response.json()["choices"][0]["message"]["content"]
                if not isinstance(text, str):
                    raise ValueError("vision response content is not text")
                text = text.strip()
                fenced = _JSON_FENCE.fullmatch(text)
                raw = json.loads(fenced[1] if fenced else text)
                return normalize_tags(raw).model_dump()
            except (ValueError, KeyError, IndexError, TypeError, RecursionError, InvalidTags):
                message = "视觉模型返回的标签不可用"

        # Raise outside the except blocks so no provider exception is chained.
        raise RecognitionUpstreamError(message)


def build_vision_analyzer(settings: Settings) -> VisionAnalyzer:
    """Choose offline recognition only when the vision provider is unconfigured."""
    if not settings.vision_enabled:
        return HeuristicVisionAnalyzer()
    return OpenAICompatibleVisionAnalyzer(settings)
