"""Virtual try-on through the project's OpenAI-compatible image-edit relay."""
from __future__ import annotations

import asyncio
import base64
import binascii
import uuid

import httpx

from .errors import TryonConfigurationError, TryonProviderError
from .provider import ProviderResult


class RelayEditProvider:
    """Synchronous edits are checkpointed before their remote side effect.

    A crash after submission has uncertain billing state. The stored attempt ID is
    sent as Idempotency-Key and must be reconciled rather than silently resubmitted.
    """
    def __init__(self, settings, *, transport=None):
        self.settings = settings
        self.transport = transport
        self._cache = settings.runtime_dir / "provider-results"
        self._cache.mkdir(parents=True, exist_ok=True)
        if not settings.image_edit_model:
            raise TryonConfigurationError("中转站试穿需要 XCLOSET_IMAGE_EDIT_MODEL")

    async def submit(self, person, garment):
        raise TryonConfigurationError("Relay edits require checkpointed submission")

    async def submit_for_job(self, ctx, person, garment):
        progress = ctx.param("_progress", {})
        submission = progress.get("relay_submission_id")
        if submission and progress.get("relay_submission_state") == "submitting":
            if len(submission) == 32 and all(c in "0123456789abcdef" for c in submission):
                cached = self._cache / f"{submission}.png"
                if cached.is_file():
                    result = await self.poll(submission)
                    ctx.checkpoint(provider_task_id=submission, relay_submission_state="completed")
                    return result
            raise TryonProviderError("上次图像生成提交状态未确认，请先核对中转站账单或请求记录", retryable=False)
        submission = uuid.uuid4().hex
        ctx.checkpoint(relay_submission_id=submission, relay_submission_state="submitting")
        key = self.settings.vision_api_key.get_secret_value()
        try:
            async with asyncio.timeout(self.settings.tryon_timeout):
                async with httpx.AsyncClient(transport=self.transport, timeout=self.settings.tryon_timeout, follow_redirects=False, trust_env=False) as client:
                    response = await client.post(
                        f"{self.settings.vision_base_url.rstrip('/')}/images/edits",
                        headers={"Authorization": f"Bearer {key}", "Idempotency-Key": submission},
                        data={
                            "model": self.settings.image_edit_model,
                            "prompt": "Use image 1 as the person and image 2 as the upper-body garment. Generate a realistic virtual try-on photo of the same person wearing exactly that garment. Preserve identity, pose, body proportions, background, garment color, pattern, and logos. Return only the resulting photo.",
                            "size": "1024x1024",
                            "n": "1",
                        },
                        files=[("image[]", ("person.png", person.data, person.media_type)), ("image[]", ("garment.png", garment.data, garment.media_type))],
                    )
            response.raise_for_status()
            value = response.json()["data"][0].get("b64_json")
            if not isinstance(value, str) or len(value) > self.settings.max_image_bytes * 2:
                raise ValueError
            content = base64.b64decode(value, validate=True)
            if not content or len(content) > self.settings.max_image_bytes:
                raise ValueError
        except (TimeoutError, httpx.HTTPError):
            raise TryonProviderError("中转站图像生成失败或超时，请核对请求记录后重试", retryable=False) from None
        except (ValueError, KeyError, TypeError, IndexError, binascii.Error):
            raise TryonProviderError("中转站须返回 data[0].b64_json 的有效图片", retryable=False) from None
        path = self._cache / f"{submission}.png"
        temporary = self._cache / f"{submission}.partial"
        temporary.write_bytes(content)
        temporary.replace(path)
        ctx.checkpoint(provider_task_id=submission, relay_submission_state="completed")
        return ProviderResult(task_id=submission, result_bytes=content, media_type="image/png")

    async def poll(self, task_id):
        if len(task_id) != 32 or any(c not in "0123456789abcdef" for c in task_id):
            raise TryonProviderError("图像生成任务标识无效", retryable=False)
        path = self._cache / f"{task_id}.png"
        if not path.is_file():
            raise TryonProviderError("图像生成结果待恢复，请核对已保存的任务结果", retryable=False)
        if path.stat().st_size > self.settings.max_image_bytes:
            raise TryonProviderError("生成图片大小超过限制", retryable=False)
        content = await asyncio.to_thread(path.read_bytes)
        return ProviderResult(task_id=task_id, result_bytes=content)

    async def download_result(self, result):
        if not result.result_bytes:
            raise TryonProviderError("图像生成未返回图片", retryable=False)
        return result.result_bytes
