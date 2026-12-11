"""Garment vision requests use fake inputs and HTTPX's in-process transport only."""

from __future__ import annotations

import asyncio
import base64
import json
import traceback

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.liuboyuan.images import Image, ImageNotFound, InMemoryImageStore, InvalidImage
from app.liuboyuan.recognition import (
    GarmentRecognitionService,
    HeuristicVisionAnalyzer,
    RecognitionUpstreamError,
)
from app.liuboyuan.vision_api import OpenAICompatibleVisionAnalyzer, build_vision_analyzer

_KEY = "test-only-vision-key"
_PROVIDER_DETAIL = "private-provider-debug-detail"
_CONFIG = {
    "vision_api_key": _KEY,
    "vision_base_url": "https://gateway.invalid/v1/",
    "vision_model": "test-vision-model",
}
_IMAGE = Image(
    image_id="private-image-id",
    image_url="https://private.invalid/signed-image?token=private-token",
    media_type="application/octet-stream",
)
_JPEG = b"\xff\xd8\xfftest-bytes"
_PNG = b"\x89PNG\r\n\x1a\ntest-bytes"


@pytest.fixture(autouse=True)
def clean_vision_environment(monkeypatch):
    for name in (*_CONFIG, "vision_timeout"):
        monkeypatch.delenv(f"XCLOSET_{name.upper()}", raising=False)


def _settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **(_CONFIG | kwargs))


def _adapter(handler, **kwargs) -> OpenAICompatibleVisionAnalyzer:
    return OpenAICompatibleVisionAnalyzer(
        _settings(**kwargs), transport=httpx.MockTransport(handler)
    )


def _reply(text: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": text}}], "debug": _PROVIDER_DETAIL},
    )


def test_offline_is_default_and_timeout_alone_does_not_enable_vision():
    default = Settings(_env_file=None)
    assert default.vision_timeout == 20.0
    assert isinstance(build_vision_analyzer(default), HeuristicVisionAnalyzer)
    assert isinstance(
        build_vision_analyzer(Settings(_env_file=None, vision_timeout=12)), HeuristicVisionAnalyzer
    )
    with pytest.raises(ValueError, match="XCLOSET_VISION_API_KEY"):
        OpenAICompatibleVisionAnalyzer(default)


def test_complete_env_config_selects_remote_and_masks_key(monkeypatch):
    for name, value in _CONFIG.items():
        monkeypatch.setenv(f"XCLOSET_{name.upper()}", f" {value} ")
    monkeypatch.setenv("XCLOSET_VISION_TIMEOUT", "25")
    settings = Settings(_env_file=None)
    assert settings.vision_timeout == 25.0
    assert settings.vision_model == _CONFIG["vision_model"]
    assert _KEY not in repr(settings)
    assert _KEY not in settings.model_dump_json()
    assert isinstance(build_vision_analyzer(settings), OpenAICompatibleVisionAnalyzer)


@pytest.mark.parametrize("missing", _CONFIG.keys())
def test_partial_configuration_fails_safely(missing):
    with pytest.raises(ValidationError, match=f"XCLOSET_{missing.upper()}") as error:
        _settings(**{missing: "   "})
    assert _KEY not in str(error.value)


@pytest.mark.parametrize(
    "url",
    ["gateway.invalid/v1", "file:///v1", "https://", "https://u:password@gateway.invalid/v1",
     "https://gateway.invalid:70000/v1", "https://gateway.invalid/v1?token=password"],
)
def test_invalid_url_fails_as_configuration_error(url):
    with pytest.raises(ValidationError, match="XCLOSET_VISION_BASE_URL") as error:
        _settings(vision_base_url=url)
    assert _KEY not in str(error.value)
    assert "password" not in str(error.value)


@pytest.mark.parametrize("timeout", [0, -1, float("inf")])
def test_invalid_timeout_fails_as_configuration_error(timeout):
    with pytest.raises(ValidationError, match="vision_timeout"):
        _settings(vision_timeout=timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize(("picture", "media_type", "fenced"), [
    (_JPEG, "image/jpeg", False),
    (_PNG, "image/png", True),
])
async def test_chat_request_and_tags_mapping(picture, media_type, fenced):
    expected = {
        "category": "outerwear", "color": "navy", "pattern": "solid", "fit": "regular",
        "warmth": "warm", "style_tags": ["minimal", "casual"],
    }
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "POST"
        assert request.url == "https://gateway.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {_KEY}"
        assert request.headers["Content-Type"] == "application/json"
        assert request.extensions["timeout"]["read"] == 24.0
        assert request.content.find(_KEY.encode()) == -1
        assert request.content.find(_IMAGE.image_id.encode()) == -1
        assert request.content.find(_IMAGE.image_url.encode()) == -1
        payload = json.loads(request.content)
        assert payload["model"] == _CONFIG["vision_model"]
        message, = payload["messages"]
        assert message["role"] == "user"
        prompt, image_part = message["content"]
        assert prompt["type"] == "text"
        assert all(field in prompt["text"] for field in expected)
        assert image_part["type"] == "image_url"
        prefix, encoded = image_part["image_url"]["url"].split(",", 1)
        assert prefix == f"data:{media_type};base64"
        assert base64.b64decode(encoded, validate=True) == picture
        text = json.dumps(expected | {"color": " navy "})
        return _reply(f"```json\n{text}\n```" if fenced else text)

    result = await _adapter(handler, vision_timeout=24).analyze_garment(_IMAGE, picture)
    assert result == expected
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_optional_tags_use_contract_defaults():
    analyzer = _adapter(lambda _: _reply('{"category":"top","color":"white"}'))
    assert await analyzer.analyze_garment(_IMAGE, _JPEG) == {
        "category": "top", "color": "white", "pattern": None, "fit": None,
        "warmth": None, "style_tags": [],
    }


async def _assert_safe_failure(analyzer, message: str) -> None:
    with pytest.raises(RecognitionUpstreamError) as error:
        await analyzer.analyze_garment(_IMAGE, _JPEG)
    exc = error.value
    assert exc.to_error() == {"code": "UPSTREAM_FAILED", "message": message, "retryable": True}
    assert exc.__cause__ is None and exc.__context__ is None
    trace = "".join(traceback.format_exception(exc))
    assert _KEY not in trace and _PROVIDER_DETAIL not in trace


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [307, 401, 503])
async def test_non_success_http_is_a_sanitized_upstream_failure(status):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status,
            headers={"Location": "https://other.invalid/redirect"},
            json={"error": f"{_PROVIDER_DETAIL}: {_KEY}"},
        )

    await _assert_safe_failure(_adapter(handler), f"视觉模型请求失败（HTTP {status}）")
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("error_type", "message"), [
    (httpx.ConnectError, "视觉模型连接失败"),
    (httpx.ReadTimeout, "视觉模型请求超时"),
])
async def test_httpx_transport_errors_are_sanitized(error_type, message):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error_type(f"{_PROVIDER_DETAIL}: {_KEY}", request=request)

    await _assert_safe_failure(_adapter(handler), message)


@pytest.mark.asyncio
async def test_total_deadline_applies_even_when_transport_does_not_time_out():
    async def handler(_: httpx.Request) -> httpx.Response:
        await asyncio.Future()
        pytest.fail("mock request was not cancelled")

    await asyncio.wait_for(
        _assert_safe_failure(_adapter(handler, vision_timeout=0.01), "视觉模型请求超时"),
        timeout=1,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    lambda: httpx.Response(200, text=f"not JSON {_PROVIDER_DETAIL}"),
    lambda: httpx.Response(200, json={"choices": [], "debug": _PROVIDER_DETAIL}),
    lambda: _reply({"not": "text"}),
    lambda: _reply(f"{{ malformed JSON {_PROVIDER_DETAIL} {_KEY}"),
    lambda: _reply(json.dumps({"category": "invalid", "color": "black"})),
    lambda: _reply(json.dumps({"category": "top", "color": "blue", _PROVIDER_DETAIL: _KEY})),
])
async def test_bad_response_is_a_sanitized_upstream_failure(reply):
    await _assert_safe_failure(_adapter(lambda _: reply()), "视觉模型返回的标签不可用")


@pytest.mark.asyncio
async def test_invalid_bytes_and_another_users_image_never_reach_transport():
    def handler(_: httpx.Request) -> httpx.Response:
        pytest.fail("unexpected model request")

    analyzer = _adapter(handler)
    with pytest.raises(InvalidImage):
        await analyzer.analyze_garment(_IMAGE, b"not an image")

    images = InMemoryImageStore()
    image = await images.add("owner", _JPEG)
    recognition = GarmentRecognitionService(images=images, vision=analyzer)
    with pytest.raises(ImageNotFound):
        await recognition.analyze("different-user", image.image_id)
