from __future__ import annotations

import base64
from types import SimpleNamespace

import httpx
import pytest

from app.shared.models import Category
from app.tryon.errors import PersonInvalid, QualityFailed, TryonProviderError
from app.tryon.provider import FashnProvider, ImageInput, ProviderResult
from app.tryon.quality import QualityInspector
from app.tryon.service import build_handler


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class Ctx:
    def __init__(self, params=None):
        self.user_id = "u1"
        self.params = dict(params or {})
        self.stages = []
        self.checkpoints = []

    def param(self, name, default=None):
        return self.params.get(name, default)

    def set_stage(self, stage):
        self.stages.append(stage)

    def checkpoint(self, **values):
        progress = dict(self.params.get("_progress", {}))
        progress.update(values)
        self.params["_progress"] = progress
        self.checkpoints.append(values)


class Images:
    def __init__(self):
        self.items = {
            "person": SimpleNamespace(image_id="person", image_url="/person", media_type="image/jpeg"),
            "top-image": SimpleNamespace(image_id="top-image", image_url="/top", media_type="image/jpeg"),
        }
        self.saved = []

    async def get(self, user_id, image_id):
        return self.items[image_id]

    async def content(self, user_id, image_id):
        assert user_id == 'u1'
        return b'authorized input ' + image_id.encode()

    async def add(self, user_id, data, content_type=None):
        image = SimpleNamespace(image_id=f"saved-{len(self.saved)}", image_url="/media/saved", media_type="image/png")
        self.saved.append((user_id, data, content_type))
        return image


class Provider:
    def __init__(self, results):
        self.results = list(results)
        self.submit_calls = 0
        self.poll_calls = []

    async def submit(self, person, garment):
        self.submit_calls += 1
        return ProviderResult(task_id=f"task-{self.submit_calls}")

    async def poll(self, task_id):
        self.poll_calls.append(task_id)
        return ProviderResult(task_id=task_id, result_bytes=self.results.pop(0), media_type="image/png")

    async def download_result(self, result):
        return result.result_bytes


class Inspector:
    def __init__(self, person=True, results=None):
        self.person = person
        self.results = list(results or [True])
        self.result_args = []

    async def check_person(self, content):
        return self.person

    async def check_result(self, person, garment, generated):
        self.result_args.append((person, garment, generated))
        return self.results.pop(0)


@pytest.fixture
def services(monkeypatch):
    images = Images()
    services = SimpleNamespace(images=images, db=object(), settings=SimpleNamespace())
    outfit = SimpleNamespace(outfit_id="outfit", garment_ids=["top"])
    garment = SimpleNamespace(
        garment_id="top", image_id="top-image", image_url="/top", tags=SimpleNamespace(category=Category.top)
    )
    monkeypatch.setattr("app.tryon.service.repo.get_outfit", lambda db, user_id, outfit_id: outfit)
    monkeypatch.setattr("app.tryon.service.repo.get_garment", lambda db, user_id, garment_id: garment)
    return services


@pytest.mark.asyncio
async def test_success_uses_top_and_persists_provider_task(services):
    provider = Provider([PNG])
    inspector = Inspector()
    ctx = Ctx({"outfit_id": "outfit", "person_image_id": "person"})

    result = await build_handler(services, provider, inspector)(ctx)

    assert result["image_id"] == "saved-0"
    assert provider.submit_calls == 1
    assert provider.poll_calls == ["task-1"]
    assert len(inspector.result_args[0]) == 3
    assert ctx.params["_progress"]["provider_task_id"] == "task-1"


@pytest.mark.asyncio
async def test_recovery_polls_saved_task_without_resubmitting(services):
    provider = Provider([PNG])
    inspector = Inspector()
    ctx = Ctx(
        {
            "outfit_id": "outfit",
            "person_image_id": "person",
            "_progress": {"provider_task_id": "already-paid", "attempt": 0},
        }
    )
    provider.results = [PNG]

    result = await build_handler(services, provider, inspector)(ctx)

    assert result["image_id"] == "saved-0"
    assert provider.submit_calls == 0
    assert provider.poll_calls == ["already-paid"]


@pytest.mark.asyncio
async def test_person_failure_does_not_call_provider(services):
    provider = Provider([PNG])
    ctx = Ctx({"outfit_id": "outfit", "person_image_id": "person"})

    with pytest.raises(PersonInvalid):
        await build_handler(services, provider, Inspector(person=False))(ctx)
    assert provider.submit_calls == 0


@pytest.mark.asyncio
async def test_quality_retries_once_then_fails(services):
    provider = Provider([PNG, PNG])
    inspector = Inspector(results=[False, False])
    ctx = Ctx({"outfit_id": "outfit", "person_image_id": "person"})

    with pytest.raises(QualityFailed):
        await build_handler(services, provider, inspector)(ctx)
    assert provider.submit_calls == 2
    assert provider.poll_calls == ["task-1", "task-2"]
    assert services.images.saved == []


@pytest.mark.asyncio
async def test_sync_submit_for_job_result_does_not_poll(services):
    class SyncProvider(Provider):
        async def submit_for_job(self, ctx, person, garment):
            self.submit_calls += 1
            return ProviderResult(task_id="sync", result_bytes=PNG, media_type="image/png")

        async def poll(self, task_id):
            raise AssertionError("synchronous result must not be polled")

    provider = SyncProvider([])
    result = await build_handler(services, provider, Inspector())(
        Ctx({"outfit_id": "outfit", "person_image_id": "person"})
    )
    assert result["image_id"] == "saved-0"
    assert provider.submit_calls == 1


@pytest.mark.asyncio
async def test_quality_gateway_parses_json_text_and_rejects_string_bool():
    class Gateway:
        async def complete_json(self, prompt, images):
            return '{"ok": true}' if "第一张图" in prompt else '{"ok": "false"}'

    checker = QualityInspector(Gateway())
    assert await checker.check_person(PNG) is True
    with pytest.raises(TryonProviderError, match="布尔"):
        await checker.check_result(PNG, PNG, PNG)


@pytest.mark.asyncio
async def test_fashn_protocol_and_result_host_guard():
    calls = []

    async def handler(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"id": "p1", "error": None})
        if request.url.path == "/v1/status/p1":
            return httpx.Response(200, json={"id": "p1", "status": "completed", "output": ["https://cdn.fashn.ai/result.png"]})
        if request.url.host == "cdn.fashn.ai":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=PNG, headers={"Content-Type": "image/png"})
        return httpx.Response(404)

    settings = {
        "tryon_api_key": "server-key",
        "tryon_timeout": 1,
        "tryon_poll_interval": 0,
        "max_image_bytes": 1024 * 1024,
    }
    provider = FashnProvider(settings, transport=httpx.MockTransport(handler))
    submitted = await provider.submit(ImageInput(PNG, "image/png"), ImageInput(PNG, "image/png"))
    completed = await provider.poll(submitted.task_id)
    assert await provider.download_result(completed) == PNG
    assert calls[0].url == "https://api.fashn.ai/v1/run"
    assert calls[0].headers["authorization"] == "Bearer server-key"

    with pytest.raises(TryonProviderError):
        await provider.download_result(ProviderResult(task_id="p1", result_url="http://127.0.0.1/x"))


@pytest.mark.asyncio
async def test_checkpoint_failure_and_ambiguous_submit_never_recharge(services):
    provider = Provider([PNG])
    run = build_handler(services, provider, Inspector())
    ctx = Ctx({"outfit_id": "outfit", "person_image_id": "person"})
    def broken(**values):
        raise OSError('offline')
    ctx.checkpoint = broken
    with pytest.raises(OSError):
        await run(ctx)
    assert provider.submit_calls == 0
    ctx.params['_progress'] = {'submitting': True, 'attempt': 0}
    with pytest.raises(TryonProviderError, match='不会自动重投'):
        await run(ctx)
    assert provider.submit_calls == 0


@pytest.mark.asyncio
async def test_original_rejected_retry_succeeds_and_terminal_failure_is_final(services):
    original = await services.images.content('u1', 'person')
    ctx = Ctx({'outfit_id': 'outfit', 'person_image_id': 'person'})
    provider = Provider([original, PNG])
    await build_handler(services, provider, Inspector())(ctx)
    assert provider.submit_calls == 2
    assert services.images.saved == [('u1', PNG, 'image/png')]
    ctx.params['_progress'] = {'attempt': 1, 'quality_failed': True, 'provider_task_id': 'task-2'}
    with pytest.raises(QualityFailed):
        await build_handler(services, provider, Inspector())(ctx)
    assert provider.submit_calls == 2
    assert provider.poll_calls == ['task-1', 'task-2']


@pytest.mark.asyncio
async def test_user_membership_category_and_missing_inspector(services, monkeypatch):
    from app.core.errors import InvalidInput, NotFound
    from app.tryon.errors import TryonConfigurationError
    provider = Provider([PNG])
    ctx = Ctx({'outfit_id': 'outfit', 'person_image_id': 'person'})
    run = build_handler(services, provider, Inspector())
    with pytest.raises(InvalidInput):
        await run(ctx, user_id='other')
    with pytest.raises(InvalidInput):
        await run(ctx, garment_id='not-in-outfit')
    with pytest.raises(TryonConfigurationError):
        await build_handler(services, provider, None)(ctx)
    monkeypatch.setattr('app.tryon.service.repo.get_garment', lambda *a: SimpleNamespace(tags=SimpleNamespace(category=Category.bottom)))
    with pytest.raises(InvalidInput):
        await run(ctx)
    monkeypatch.setattr('app.tryon.service.repo.get_outfit', lambda *a: None)
    with pytest.raises(NotFound):
        await run(ctx)
    assert provider.submit_calls == 0


@pytest.mark.asyncio
async def test_cdn_stops_reading_oversized_stream_without_credentials():
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'123'
            yield b'456'
            raise AssertionError('read beyond configured limit')
    def cdn(request):
        assert 'authorization' not in request.headers
        return httpx.Response(200, stream=Stream())
    provider = FashnProvider({'tryon_api_key': 'test', 'max_image_bytes': 4}, transport=httpx.MockTransport(cdn))
    with pytest.raises(TryonProviderError, match='大小限制'):
        await provider.download_result(ProviderResult('id', 'https://cdn.fashn.ai/r.png'))
