"""FASHN tryon-v1.6. Protocol references:
https://docs.fashn.ai/api-reference/tryon-v1-6
https://docs.fashn.ai/guides/tryon-python-quickstart-guide.md
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import math
import re
import socket
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

import httpx

from .errors import TryonConfigurationError, TryonProviderError


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    media_type: str


@dataclass(frozen=True)
class ProviderResult:
    task_id: str
    result_url: str | None = None
    result_bytes: bytes | None = None
    media_type: str = "image/png"


class TryonProvider(Protocol):
    async def submit(self, person: ImageInput, garment: ImageInput) -> ProviderResult: ...
    async def poll(self, task_id: str) -> ProviderResult: ...
    async def download_result(self, result: ProviderResult) -> bytes: ...


def _setting(settings: Any, key: str, default: Any = None) -> Any:
    return settings.get(key, default) if isinstance(settings, Mapping) else getattr(settings, key, default)


def _data_uri(image: ImageInput) -> str:
    return f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"


def _task_id(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise TryonProviderError("FASHN prediction id 无效", retryable=False)
    return value


class FashnProvider:
    def __init__(self, settings: Any, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        key = _setting(settings, "tryon_api_key")
        self._key = (key.get_secret_value() if hasattr(key, "get_secret_value") else str(key or "")).strip()
        if not self._key:
            raise TryonConfigurationError("真实试穿缺少 XCLOSET_TRYON_API_KEY")
        self.model = _setting(settings, "tryon_model", "tryon-v1.6")
        if self.model != "tryon-v1.6":
            raise TryonConfigurationError("FASHN 仅支持已验证的 tryon-v1.6")
        self.base_url = str(_setting(settings, "tryon_base_url", "https://api.fashn.ai/v1")).rstrip("/")
        api = httpx.URL(self.base_url)
        if api.scheme != "https" or not api.host or api.userinfo or api.query or api.fragment:
            raise TryonConfigurationError("tryon_base_url 必须是服务端配置的 HTTPS API 地址")
        poll = _setting(settings, "tryon_poll_url") or f"{self.base_url}/status/{{task_id}}"
        target = httpx.URL(poll.replace("{task_id}", "prediction"))
        if (poll.count("{task_id}") != 1 or target.scheme != api.scheme or target.host != api.host
                or target.port != api.port or target.userinfo or target.query or target.fragment):
            raise TryonConfigurationError("tryon_poll_url 必须是同源且含 {task_id} 的轮询模板")
        self._poll_url = poll
        self.timeout = float(_setting(settings, "tryon_timeout", 120))
        self.poll_interval = float(_setting(settings, "tryon_poll_interval", 1))
        self.max_bytes = int(_setting(settings, "max_image_bytes", 10 * 1024 * 1024))
        if not (math.isfinite(self.timeout) and self.timeout > 0 and math.isfinite(self.poll_interval)
                and self.poll_interval >= 0 and self.max_bytes > 0):
            raise TryonConfigurationError("试穿超时、轮询间隔或图片大小限制无效")
        hosts = _setting(settings, "tryon_result_hosts", "cdn.fashn.ai")
        self.result_hosts = {h.strip().lower() for h in (hosts.split(",") if isinstance(hosts, str) else hosts)}
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=self.timeout, trust_env=False, follow_redirects=False)

    async def _json(self, method: str, url: str, **kwargs: Any) -> dict:
        try:
            async with self._client() as client:
                response = await client.request(method, url, headers={"Authorization": f"Bearer {self._key}"}, **kwargs)
                response.raise_for_status()
                payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except httpx.HTTPStatusError as exc:
            raise TryonProviderError(f"FASHN API HTTP {exc.response.status_code}", retryable=method == "GET" and exc.response.status_code >= 500) from None
        except (ValueError, httpx.HTTPError):
            raise TryonProviderError("FASHN 请求失败或响应格式无效", retryable=method == "GET") from None

    async def submit(self, person: ImageInput, garment: ImageInput) -> ProviderResult:
        try:
            async with asyncio.timeout(self.timeout):
                payload = await self._json("POST", f"{self.base_url}/run", json={
                    "model_name": self.model,
                    "inputs": {"model_image": _data_uri(person), "garment_image": _data_uri(garment),
                               "category": "tops", "output_format": "png", "return_base64": False},
                })
        except TimeoutError:
            raise TryonProviderError("FASHN 提交超时，请核对供应商记录", retryable=False) from None
        if payload.get("error"):
            raise TryonProviderError("FASHN 拒绝提交试穿任务", retryable=False)
        return ProviderResult(task_id=_task_id(payload.get("id")))

    async def poll(self, task_id: str) -> ProviderResult:
        url = self._poll_url.replace("{task_id}", _task_id(task_id))
        try:
            async with asyncio.timeout(self.timeout):
                while True:
                    payload = await self._json("GET", url)
                    if payload.get("id", task_id) != task_id:
                        raise TryonProviderError("FASHN 返回了不匹配的任务", retryable=False)
                    status = payload.get("status")
                    if status == "completed":
                        output = payload.get("output")
                        if isinstance(output, list) and output and isinstance(output[0], str) and output[0]:
                            return ProviderResult(task_id, result_url=output[0])
                        raise TryonProviderError("FASHN 完成响应缺少 output 图片")
                    if status == "failed" or status not in ("starting", "in_queue", "processing"):
                        raise TryonProviderError("FASHN 生成失败或状态无效", retryable=False)
                    await asyncio.sleep(self.poll_interval)
        except TimeoutError:
            raise TryonProviderError("FASHN 轮询超时；保留已有任务供恢复") from None

    async def download_result(self, result: ProviderResult) -> bytes:
        raw = result.result_url or ""
        if raw.startswith("data:"):
            header, _, encoded = raw.partition(",")
            if header not in ("data:image/png;base64", "data:image/jpeg;base64") or len(encoded) > 4 * ((self.max_bytes + 2) // 3):
                raise TryonProviderError("结果图片类型或大小不符合限制")
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise TryonProviderError("结果不是有效的 base64 图片") from None
            if not 0 < len(data) <= self.max_bytes:
                raise TryonProviderError("结果图片为空或超过限制")
            return data
        try:
            url = httpx.URL(raw)
            host = url.host
            if (url.scheme != "https" or host not in self.result_hosts or url.port not in (None, 443)
                    or url.userinfo or url.fragment or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}", host)
                    or host.endswith((".localhost", ".local", ".internal"))):
                raise TryonProviderError("结果必须使用供应商允许的 HTTPS 域名", retryable=False)
            # No proxy, redirects, credentials or shared cookies on the CDN connection.
            headers = {"Host": host, "Accept-Encoding": "identity"}
            async with asyncio.timeout(self.timeout):
                if self.transport is None:
                    # Pin the verified address while retaining TLS hostname verification.
                    addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
                    ips = [ipaddress.ip_address(addr[4][0]) for addr in addresses]
                    if not ips or not all(ip.is_global and not ip.is_multicast for ip in ips):
                        raise TryonProviderError("供应商结果地址不能指向本地或保留网络", retryable=False)
                    url = url.copy_with(host=str(ips[0]))
                async with self._client() as client, client.stream(
                    "GET", url, headers=headers, extensions={"sni_hostname": host}
                ) as response:
                    response.raise_for_status()
                    size = response.headers.get("content-length")
                    if size is not None and not 0 <= int(size) <= self.max_bytes:
                        raise TryonProviderError("结果图片超过大小限制")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise TryonProviderError("结果图片须使用未压缩的 HTTP 传输")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > self.max_bytes:
                            raise TryonProviderError("结果图片超过大小限制")
                        content.extend(chunk)
                    if not content:
                        raise TryonProviderError("结果图片为空")
                    return bytes(content)
        except (TimeoutError, ValueError, OSError, httpx.HTTPError, httpx.InvalidURL):
            raise TryonProviderError("供应商结果图片下载失败") from None


class MockProvider:
    """Test-only provider requiring explicit generated bytes."""
    def __init__(self, result_bytes: bytes | None = None, media_type: str = "image/png") -> None:
        self.result_bytes = result_bytes
        self.media_type = media_type
        self.submissions: list[str] = []

    async def submit(self, person: ImageInput, garment: ImageInput) -> ProviderResult:
        if not self.result_bytes:
            raise TryonConfigurationError("MockProvider 需要显式提供 result_bytes")
        task_id = f"mock-{len(self.submissions) + 1}"
        self.submissions.append(task_id)
        return ProviderResult(task_id)

    async def poll(self, task_id: str) -> ProviderResult:
        if task_id not in self.submissions:
            raise TryonProviderError("Mock provider task 不存在", retryable=False)
        return ProviderResult(task_id, result_bytes=self.result_bytes, media_type=self.media_type)

    async def download_result(self, result: ProviderResult) -> bytes:
        return result.result_bytes or b""
