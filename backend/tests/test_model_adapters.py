from __future__ import annotations

import base64
import json
import traceback

import httpx
import pytest

from app.core.config import Settings
from app.integration.model_gateway import ModelGateway, ModelGatewayError, ModelGatewayParseError
from app.integration.model_review import ModelVisualReview, build_model_visual_review
from app.liuboyuan.images import InMemoryImageStore, ImageNotFound
from app.liuboyuan.model_trends import build_model_style_extractor
from app.liuboyuan.trends import FetchedPage
from app.shared.models import Garment, Profile, RecommendationDraft, ReviewResult, Tags, Weather
from app.tangruibin.context import ModelContextCompressor, compress, compress_with_model
from app.tangruibin.model_stylist import ModelStylist, build_model_stylist
from app.tangruibin.schemas import ChatMessage


VISION_KEY = "mock-vision-secret"
TEXT_KEY = "mock-text-secret"
JPEG = b"\xff\xd8\xffmock-image-bytes"


def settings(**overrides):
    base = {
        "vision_api_key": VISION_KEY,
        "vision_base_url": "https://vision.invalid/v1",
        "vision_model": "vision-test",
        "text_api_key": TEXT_KEY,
        "text_base_url": "https://text.invalid/v1",
        "text_model": "text-test",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.mark.asyncio
async def test_gateway_posts_openai_chat_and_returns_text_without_key_leak():
    requests = []

    def handler(request):
        requests.append(request)
        body = json.loads(request.content)
        assert request.url == "https://vision.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {VISION_KEY}"
        assert body["model"] == "vision-test"
        assert body["response_format"] == {"type": "json_object"}
        return reply('{"ok":true}')

    gateway = ModelGateway.from_settings(settings(), "vision", transport=httpx.MockTransport(handler))
    assert await gateway.complete("prompt") == '{"ok":true}'
    assert len(requests) == 1
    assert VISION_KEY not in repr(gateway)


@pytest.mark.asyncio
async def test_gateway_failure_does_not_expose_provider_body_or_credentials():
    detail = "provider-internal-detail"

    def handler(_):
        return httpx.Response(401, text=f"{detail} {VISION_KEY}")

    gateway = ModelGateway.from_settings(settings(), "vision", transport=httpx.MockTransport(handler))
    with pytest.raises(ModelGatewayError) as captured:
        await gateway.complete("prompt")
    formatted = "".join(traceback.format_exception(captured.value))
    assert "HTTP 401" in str(captured.value)
    assert detail not in formatted and VISION_KEY not in formatted
    assert captured.value.__cause__ is None


@pytest.mark.asyncio
async def test_gateway_http400_includes_only_redacted_provider_diagnostic():
    def handler(_):
        return httpx.Response(
            400,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "unsupported_parameter",
                    "param": "response_format",
                    "message": f"unsupported response_format for {VISION_KEY}",
                }
            },
        )

    gateway = ModelGateway.from_settings(
        settings(), "vision", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ModelGatewayError) as captured:
        await gateway.complete_json("prompt")
    text = str(captured.value)
    assert "HTTP 400" in text
    assert "unsupported_parameter" in text
    assert "response_format" in text
    assert VISION_KEY not in text


    async def timeout_handler(_):
        import asyncio
        await asyncio.Future()

    timeout_gateway = ModelGateway.from_settings(
        settings(vision_timeout=0.01), "vision", transport=httpx.MockTransport(timeout_handler)
    )
    with pytest.raises(ModelGatewayError, match="超时"):
        await timeout_gateway.complete("prompt")

    bad_gateway = ModelGateway.from_settings(
        settings(), "vision", transport=httpx.MockTransport(lambda _: reply("not json"))
    )
    assert await bad_gateway.complete("prompt") == "not json"
    from app.integration.model_gateway import parse_json_text
    with pytest.raises(ModelGatewayParseError):
        parse_json_text("not json")


@pytest.mark.asyncio
async def test_stylist_sends_only_user_authorized_images_and_rejects_unknown_ids():
    images = InMemoryImageStore()
    image = await images.add("u1", JPEG)
    garment = Garment(
        garment_id="g1", image_id=image.image_id, image_url=image.image_url,
        tags=Tags(category="top", color="blue"),
    )
    seen = {}

    def handler(request):
        body = json.loads(request.content)
        user_message = body["messages"][-1]["content"]
        image_url = user_message[1]["image_url"]["url"]
        seen["data_url"] = image_url
        seen["prompt"] = user_message[0]["text"]
        return reply('{"outfits":[{"garment_ids":["g1"],"reason":"搭配"}]}')

    gateway = ModelGateway.from_settings(settings(), "vision", transport=httpx.MockTransport(handler))
    stylist = ModelStylist(gateway, images=images)
    draft = await stylist.propose({"user_id": "u1", "garments": [garment]})
    assert draft.outfits[0].garment_ids == ["g1"]
    assert base64.b64decode(seen["data_url"].split(",", 1)[1]) == JPEG
    assert "confirmed_garment_ids" in seen["prompt"]
    with pytest.raises(ImageNotFound):
        await stylist.propose({"user_id": "u2", "garments": [garment]})


@pytest.mark.asyncio
async def test_stylist_rejects_model_garment_id_outside_confirmed_set():
    images = InMemoryImageStore()
    image = await images.add("u1", JPEG)
    garment = Garment(garment_id="g1", image_id=image.image_id, image_url=image.image_url,
                      tags=Tags(category="top", color="blue"))
    gateway = ModelGateway.from_settings(
        settings(), "vision", transport=httpx.MockTransport(
            lambda _: reply('{"outfits":[{"garment_ids":["other"],"reason":"x"}]}')
        )
    )
    with pytest.raises(ModelGatewayError, match="未确认"):
        await ModelStylist(gateway).propose({"user_id": "u1", "garments": [garment]})


@pytest.mark.asyncio
async def test_stylist_resolves_recent_local_media_urls_into_authorized_images():
    images = InMemoryImageStore()
    garment_image = await images.add("u1", JPEG)
    recent = [await images.add("u1", JPEG) for _ in range(3)]
    garment = Garment(
        garment_id="g1", image_id=garment_image.image_id, image_url=garment_image.image_url,
        tags=Tags(category="top", color="blue"),
    )
    captured = {}

    def handler(request):
        content = json.loads(request.content)["messages"][-1]["content"]
        captured["images"] = content[1:]
        return reply('{"outfits":[{"garment_ids":["g1"],"reason":"搭配"}]}')

    gateway = ModelGateway.from_settings(
        settings(), "vision", transport=httpx.MockTransport(handler)
    )
    stylist = ModelStylist(gateway, images=images)
    await stylist.propose({
        "user_id": "u1",
        "garments": [garment],
        "inspiration_image_urls": [item.image_url for item in recent],
    })
    assert len(captured["images"]) == 4
    assert all(part["image_url"]["url"].startswith("data:image/jpeg;base64,") for part in captured["images"])


class RuleReview:
    def __init__(self, wardrobe, result=None):
        self.wardrobe = wardrobe
        self.calls = 0
        self.result = result or ReviewResult(passed=True, issues=[])

    async def check(self, *_):
        self.calls += 1
        return self.result


class Wardrobe:
    def __init__(self, garments):
        self.garments = garments

    async def list(self, _user_id):
        return self.garments


    def __init__(self, wardrobe, result=None):
        self.wardrobe = wardrobe
        self.calls = 0
        self.result = result or ReviewResult(passed=True, issues=[])

    async def check(self, *_):
        self.calls += 1
        return self.result


class Wardrobe:
    def __init__(self, garments):
        self.garments = garments

    async def list(self, _user_id):
        return self.garments


@pytest.mark.asyncio
async def test_visual_review_runs_rules_first_and_returns_validated_issues():
    images = InMemoryImageStore()
    image = await images.add("u1", JPEG)
    garment = Garment(garment_id="g1", image_id=image.image_id, image_url=image.image_url,
                      tags=Tags(category="top", color="blue"))
    calls = []

    def handler(request):
        calls.append(request)
        assert b"data:image/jpeg;base64," in request.content
        return reply('{"passed":false,"issues":[{"garment_id":"g1","reason":"图片与标签不符"}]}')

    rule = RuleReview(Wardrobe([garment]))
    gateway = ModelGateway.from_settings(settings(), "vision", transport=httpx.MockTransport(handler))
    result = await ModelVisualReview(rule, gateway, images=images).check(
        "u1", RecommendationDraft(outfits=[{"garment_ids": ["g1"]}]), Weather(apparent_temp_c=20, rain_probability=0, wind_kph=2), Profile()
    )
    assert rule.calls == 1
    assert result.passed is False and result.issues[0].garment_id == "g1"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_failed_rule_review_skips_model_call():
    images = InMemoryImageStore()
    rule = RuleReview(None, ReviewResult(passed=False, issues=[{"garment_id": "bad", "reason": "规则失败"}]))
    gateway = ModelGateway.from_settings(
        settings(), "vision", transport=httpx.MockTransport(lambda _: pytest.fail("must not call model"))
    )
    result = await ModelVisualReview(rule, gateway, images=images).check("u1", RecommendationDraft(), None, None)
    assert not result.passed and rule.calls == 1


@pytest.mark.asyncio
async def test_context_async_model_preserves_explicit_constraints_and_sync_port():
    messages = [ChatMessage(role="user", text="通勤穿搭，避免羊毛")]
    assert compress(messages).constraints == ["通勤穿搭，避免羊毛"]

    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == "text-test"
        prompt = body["messages"][-1]["content"]
        assert "explicit_constraints" in prompt
        return reply('{"scene":"commute","preferences":["简约"],"constraints":[],"summary":"通勤简约"}')

    gateway = ModelGateway.from_settings(settings(), "text", transport=httpx.MockTransport(handler))
    result = await ModelContextCompressor(gateway).compress(
        messages, explicit_constraints=["医生要求避免羊毛"]
    )
    assert result.scene == "commute"
    assert result.constraints == ["医生要求避免羊毛"]
    result2 = await compress_with_model(messages, gateway, explicit_constraints=["显式禁忌"])
    assert result2.constraints == ["显式禁忌"]


@pytest.mark.asyncio
async def test_trend_extractor_uses_existing_callback_shape_and_provider_image_urls_only():
    seen = {}

    def handler(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        seen["prompt"] = prompt
        return reply(json.dumps({"cases": [{"image_url": "https://cdn.invalid/look.jpg", "summary": "minimal commute", "style": "minimal", "tags": ["minimal"]}]}))

    gateway = ModelGateway.from_settings(settings(), "text", transport=httpx.MockTransport(handler))
    extractor = build_model_style_extractor(settings(), gateway=gateway, allow_external_urls=True)
    page = FetchedPage(url="https://source.invalid/post", title="Look", text="minimal commute outfit", image_urls=("https://cdn.invalid/look.jpg",))
    results = await extractor.extract(page)
    assert results[0].image_url == "https://cdn.invalid/look.jpg"
    assert "cdn.invalid/look.jpg" in seen["prompt"]
    assert '"image_urls": ["https://cdn.invalid/look.jpg"]' in seen["prompt"]


@pytest.mark.asyncio
async def test_trend_extractor_maps_opaque_candidates_back_without_forwarding_image_urls():
    captured = {}

    def handler(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        captured["prompt"] = prompt
        assert "https://cdn.private.invalid/look-a.jpg" not in prompt
        assert "https://cdn.private.invalid/look-b.jpg" not in prompt
        assert "candidate-image-1" in prompt
        return reply(json.dumps({
            "cases": [
                {"image_url": "candidate-image-2", "summary": "第二张候选", "style": "minimal", "tags": ["minimal"]},
                {"image_url": "invented-image-token", "summary": "幻觉候选", "style": "casual", "tags": []},
            ]
        }))

    gateway = ModelGateway.from_settings(
        settings(), "text", transport=httpx.MockTransport(handler)
    )
    extractor = build_model_style_extractor(settings(), gateway=gateway)
    page = FetchedPage(
        url="https://source.invalid/permitted-page",
        title="Authorized page title",
        text="minimal outfit article",
        image_urls=(
            "https://cdn.private.invalid/look-a.jpg",
            "https://cdn.private.invalid/look-b.jpg",
        ),
    )
    cases = await extractor.extract(page)
    assert [case.image_url for case in cases] == [
        "https://cdn.private.invalid/look-b.jpg",
        "https://cdn.private.invalid/look-a.jpg",
    ]
    assert "https://source.invalid/permitted-page" in captured["prompt"]


def test_builders_require_explicit_model_configuration():
    with pytest.raises(ModelGatewayError):
        build_model_stylist(Settings(_env_file=None))
    with pytest.raises(ModelGatewayError):
        build_model_visual_review(Settings(_env_file=None), rule_review=RuleReview(None), images=InMemoryImageStore())
