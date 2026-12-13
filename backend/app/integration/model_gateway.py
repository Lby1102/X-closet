"""Injectable OpenAI-compatible chat gateway used by model adapters.

The gateway deliberately owns only transport concerns. Callers decide which
provider capability to use and pass already-authorized image data URLs.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

logger = logging.getLogger(__name__)

__all__ = [
    "ModelGateway",
    "ModelGatewayConfigError",
    "ModelGatewayError",
    "ModelGatewayParseError",
    "image_data_url",
    "parse_json_text",
]

_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.IGNORECASE | re.DOTALL)
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class ModelGatewayError(Exception):
    """Sanitized model-provider failure."""

    code = "MODEL_GATEWAY_FAILED"
    retryable = True

    def __init__(self, message: str, *, code: str | None = None, retryable: bool | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable

    def __str__(self) -> str:
        return self.message


class ModelGatewayConfigError(ModelGatewayError):
    code = "MODEL_CONFIG_INVALID"
    retryable = False


class ModelGatewayParseError(ModelGatewayError):
    code = "MODEL_RESPONSE_INVALID"
    retryable = False


class ModelGateway:
    """Small OpenAI-compatible ``/chat/completions`` client.

    ``transport`` and ``client`` are injectable so tests can use
    :class:`httpx.MockTransport` without making a network request.
    """

    def __init__(
        self,
        api_key: str | SecretStr | None = None,
        base_url: str | None = None,
        model: str | None = None,
        *,
        key: str | SecretStr | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        raw_key = key if key is not None else api_key
        self._api_key = self._secret_value(raw_key)
        self._base_url = (base_url or "").strip().rstrip("/")
        self._model = (model or "").strip()
        self._timeout = float(timeout)
        self._transport = transport
        self._client = client
        self._validate()

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        capability: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> "ModelGateway":
        """Build a gateway from ``vision_*`` or ``text_*`` Settings fields."""
        capability = str(capability).strip().lower()
        if capability not in {"vision", "text"}:
            raise ModelGatewayConfigError("模型能力必须是 vision 或 text", retryable=False)
        prefix = capability
        key = getattr(settings, f"{prefix}_api_key", "")
        timeout = getattr(settings, f"{prefix}_timeout", 20.0)
        return cls(
            key=key,
            base_url=getattr(settings, f"{prefix}_base_url", ""),
            model=getattr(settings, f"{prefix}_model", ""),
            timeout=timeout,
            transport=transport,
            client=client,
        )

    @property
    def model(self) -> str:
        return self._model

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(base_url={self._base_url!r}, "
            f"model={self._model!r}, timeout={self._timeout!r}, api_key='[redacted]')"
        )

    @property
    def base_url(self) -> str:
        return self._base_url

    async def complete(
        self,
        prompt: str,
        images: Sequence[str] | None = None,
        *,
        system: str | None = None,
        json_mode: bool = True,
    ) -> str:
        """Return the provider's assistant content as text.

        ``images`` must contain data URLs or intentionally approved provider
        URLs. Adapters that handle user images only pass data URLs here.
        """
        content: str | list[dict[str, Any]]
        image_values = [str(value) for value in (images or ()) if str(value)]
        if image_values:
            content = [{"type": "text", "text": str(prompt)}]
            content.extend(
                {"type": "image_url", "image_url": {"url": value}}
                for value in image_values
            )
        else:
            content = str(prompt)

        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        payload: dict[str, Any] = {"model": self._model, "messages": messages}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            async with asyncio.timeout(self._timeout):
                if self._client is not None:
                    response = await self._client.post(
                        self._endpoint,
                        headers=self._headers,
                        json=payload,
                    )
                else:
                    async with httpx.AsyncClient(
                        transport=self._transport,
                        timeout=self._timeout,
                        follow_redirects=False,
                        trust_env=False,
                    ) as client:
                        response = await client.post(
                            self._endpoint,
                            headers=self._headers,
                            json=payload,
                        )
            response.raise_for_status()
        except (TimeoutError, httpx.TimeoutException):
            raise ModelGatewayError("模型请求超时", code="MODEL_TIMEOUT") from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = _safe_error_summary(exc.response, self._api_key)
            suffix = f"：{detail}" if detail else ""
            raise ModelGatewayError(
                f"模型请求失败（HTTP {status}）{suffix}", code="MODEL_PROVIDER_FAILED"
            ) from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ModelGatewayError("模型连接失败", code="MODEL_PROVIDER_FAILED") from None
        except ModelGatewayError:
            raise
        except Exception:
            raise ModelGatewayError("模型调用失败", code="MODEL_PROVIDER_FAILED") from None

        try:
            body = response.json()
            content_value = body["choices"][0]["message"]["content"]
            if isinstance(content_value, list):
                content_value = "".join(
                    str(part.get("text", "")) if isinstance(part, Mapping) else str(part)
                    for part in content_value
                )
            if not isinstance(content_value, str) or not content_value.strip():
                raise ValueError
            return content_value.strip()
        except Exception:
            raise ModelGatewayParseError("模型返回格式不可用") from None

    async def complete_json(
        self,
        prompt: str,
        images: Sequence[str] | None = None,
        *,
        system: str | None = None,
    ) -> str:
        """JSON-text callback shape used by ``ModelStyleExtractor``.

        Some OpenAI-compatible relays reject ``response_format`` for otherwise
        usable models. Retry one time without that optional parameter after a
        sanitized HTTP 400, while keeping the JSON-only prompt contract.
        """
        try:
            return await self.complete(prompt, images, system=system, json_mode=True)
        except ModelGatewayError as exc:
            if "HTTP 400" not in exc.message:
                raise
            return await self.complete(prompt, images, system=system, json_mode=False)

    @property
    def _endpoint(self) -> str:
        return f"{self._base_url}/chat/completions"

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _secret_value(value: str | SecretStr | None) -> str:
        if isinstance(value, SecretStr):
            return value.get_secret_value().strip()
        return str(value or "").strip()

    def _validate(self) -> None:
        if not self._api_key:
            raise ModelGatewayConfigError("模型 API key 未配置", retryable=False)
        if not self._base_url:
            raise ModelGatewayConfigError("模型 base URL 未配置", retryable=False)
        if not self._model:
            raise ModelGatewayConfigError("模型名称未配置", retryable=False)
        if self._timeout <= 0 or not math.isfinite(self._timeout):
            raise ModelGatewayConfigError("模型超时必须是有限的正数", retryable=False)
        try:
            parts = urlsplit(self._base_url)
            valid = (
                parts.scheme in {"http", "https"}
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
                and parts.query == ""
                and parts.fragment == ""
                and all(char.isprintable() and not char.isspace() for char in self._base_url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ModelGatewayConfigError("模型 base URL 必须是无认证信息的 HTTP(S) 地址", retryable=False)


def image_data_url(content: bytes, media_type: str | None = None) -> str:
    """Convert authorized image bytes into a data URL without reading a URL."""
    payload = bytes(content or b"")
    detected = media_type or _sniff_media_type(payload)
    if detected not in {"image/jpeg", "image/png"}:
        raise ModelGatewayError("图片格式不可用", code="INVALID_IMAGE", retryable=False)
    encoded = base64.b64encode(payload).decode("ascii")
    return f"data:{detected};base64,{encoded}"


def parse_json_text(raw: str) -> Any:
    """Parse plain or fenced JSON and hide provider parser details."""
    text = str(raw or "").strip()
    match = _JSON_FENCE.fullmatch(text)
    if match:
        text = match.group(1).strip()
    try:
        return json.loads(text)
    except (TypeError, ValueError, RecursionError):
        raise ModelGatewayParseError("模型返回的 JSON 不可解析") from None


def _safe_error_summary(response: httpx.Response, secret: str) -> str:
    """Extract a short provider diagnostic without returning raw response data."""
    try:
        body = response.json()
    except Exception:
        return "provider_error=non_json"
    if not isinstance(body, Mapping):
        return "provider_error=invalid_body"
    error = body.get("error")
    if not isinstance(error, Mapping):
        return "provider_error=unknown_body"
    if not isinstance(error, Mapping):
        return "provider_error=unknown_body"
    safe_fields: list[str] = []
    for field in ("type", "code", "param"):
        value = error.get(field)
        if isinstance(value, (str, int, float, bool)):
            safe_fields.append(f"{field}={_redact_provider_text(str(value), secret)}")
    message = error.get("message")
    if isinstance(message, str) and message.strip():
        logger.debug("model provider diagnostic: %s", _redact_provider_text(message, secret)[:240])
    return "; ".join(safe_fields) or "provider_error=unknown"


def _redact_provider_text(value: str, secret: str) -> str:
    text = value.replace(secret, "[redacted]")
    text = re.sub(r"(?i)bearer\s+[^\s,;]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)(api[-_ ]?key|token|secret|authorization)\s*[:=]\s*[^,;\s]+", r"\1=[redacted]", text)
    text = re.sub(r"https?://[^\s)]+", "[url-redacted]", text)
    return re.sub(r"[\r\n\t]+", " ", text).strip()



def _sniff_media_type(content: bytes) -> str | None:
    if content.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if content.startswith(_PNG_MAGIC):
        return "image/png"
    return None
