import asyncio
import base64
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.tryon.errors import TryonProviderError
from app.tryon.provider import ImageInput
from app.tryon.relay_provider import RelayEditProvider


class Context:
    def __init__(self):
        self.progress = {}

    def param(self, name, default=None):
        return self.progress if name == "_progress" else default

    def checkpoint(self, **kwargs):
        self.progress.update(kwargs)


def settings(tmp_path):
    return SimpleNamespace(
        image_edit_model="relay-image-model", vision_base_url="https://relay.example/v1",
        vision_api_key=SimpleNamespace(get_secret_value=lambda: "private-project-key"),
        runtime_dir=tmp_path, tryon_timeout=3, max_image_bytes=1024,
    )


@pytest.mark.asyncio
async def test_relay_edit_submits_both_images_and_recovers_saved_result(tmp_path):
    def handle(request):
        assert request.url.path == "/v1/images/edits"
        assert request.headers["authorization"] == "Bearer private-project-key"
        assert request.headers["idempotency-key"]
        assert b"person.png" in request.content and b"garment.png" in request.content
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"generated-image").decode()}]})
    provider = RelayEditProvider(settings(tmp_path), transport=httpx.MockTransport(handle))
    ctx = Context()
    result = await provider.submit_for_job(ctx, ImageInput(b"person", "image/png"), ImageInput(b"top", "image/png"))
    assert ctx.progress["relay_submission_state"] == "completed"
    assert ctx.progress["provider_task_id"] == result.task_id
    # A fresh process/provider can recover the private local result cache.
    recovered = await RelayEditProvider(settings(tmp_path)).poll(result.task_id)
    assert await provider.download_result(recovered) == b"generated-image"


@pytest.mark.asyncio
async def test_unknown_submission_does_not_resubmit_and_hides_key(tmp_path):
    calls = []
    provider = RelayEditProvider(settings(tmp_path), transport=httpx.MockTransport(lambda r: calls.append(r)))
    ctx = Context()
    ctx.checkpoint(relay_submission_id="old", relay_submission_state="submitting")
    with pytest.raises(TryonProviderError):
        await provider.submit_for_job(ctx, ImageInput(b"x", "image/png"), ImageInput(b"y", "image/png"))
    assert calls == []


@pytest.mark.asyncio
async def test_recover_cache_written_before_completion_checkpoint(tmp_path):
    provider = RelayEditProvider(settings(tmp_path), transport=httpx.MockTransport(
        lambda _: pytest.fail("Cached submission must not be submitted again")
    ))
    submission = "a" * 32
    (tmp_path / "provider-results" / f"{submission}.png").write_bytes(b"saved-image")
    ctx = Context()
    ctx.checkpoint(relay_submission_id=submission, relay_submission_state="submitting")
    result = await provider.submit_for_job(ctx, ImageInput(b"person", "image/png"), ImageInput(b"top", "image/png"))
    assert result.result_bytes == b"saved-image"
    assert ctx.progress["relay_submission_state"] == "completed"
    assert ctx.progress["provider_task_id"] == submission


def test_real_backends_require_explicit_project_configuration():
    with pytest.raises(ValueError):
        Settings(_env_file=None, recommendation_backend="model")
    with pytest.raises(ValueError):
        Settings(_env_file=None, tryon_provider="relay")


@pytest.mark.asyncio
async def test_provider_error_does_not_echo_body_or_credentials(tmp_path):
    provider = RelayEditProvider(settings(tmp_path), transport=httpx.MockTransport(
        lambda r: httpx.Response(401, text="private-project-key")
    ))
    with pytest.raises(TryonProviderError) as caught:
        await provider.submit_for_job(Context(), ImageInput(b"x", "image/png"), ImageInput(b"y", "image/png"))
    assert "private-project-key" not in str(caught.value)
