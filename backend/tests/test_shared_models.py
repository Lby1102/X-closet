"""共享契约的字段与序列化（02 / 03）。

这一组用例的作用是**把 02 的表格变成可执行的断言**：字段名、枚举取值、必填与可选、
以及「可选标量 null / 数组 []」的序列化规则。任何人改模型改错，这里先红。
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from pydantic import ValidationError

from app.shared import contracts, models, schemas
from app.shared.models import (
    AnalyzeGarmentRequest,
    AssistantRouteRequest,
    ConversationMessage,
    CreateGarmentRequest,
    Envelope,
    FeedbackCreateRequest,
    Job,
    JobError,
    JobStatus,
    JobType,
    PlanCreateRequest,
    PlanDay,
    Preferences,
    Profile,
    Tags,
    Weather,
)


class TagsTests(unittest.TestCase):
    """02 · Tags：category*；color*；pattern?；fit?；warmth?；style_tags?。"""

    def test_minimal_fields(self):
        tags = Tags(category="top", color="white")
        self.assertEqual(tags.category.value, "top")
        self.assertEqual(tags.style_tags, [])
        self.assertIsNone(tags.pattern)
        self.assertIsNone(tags.warmth)

    def test_category_enum_is_closed(self):
        with self.assertRaises(ValidationError):
            Tags(category="pants", color="white")

    def test_warmth_enum_is_closed(self):
        with self.assertRaises(ValidationError):
            Tags(category="top", color="white", warmth="hot")

    def test_unknown_tag_field_rejected(self):
        """写错标签键要 422，而不是被静默吞掉。"""
        with self.assertRaises(ValidationError):
            Tags(category="top", color="white", size="M")

    def test_json_dump_uses_plain_strings(self):
        payload = Tags(
            category="top", color="white", warmth="light", style_tags=["casual"]
        ).model_dump(mode="json")
        self.assertEqual(payload["category"], "top")
        self.assertEqual(payload["warmth"], "light")
        self.assertEqual(payload["style_tags"], ["casual"])


class JobTests(unittest.TestCase):
    """02 · Job：状态机、stage、成功/失败互斥、可选标量与数组的序列化。"""

    def test_defaults(self):
        job = Job(job_id="job_1", type="recommendation")
        self.assertEqual(job.status, JobStatus.queued)
        self.assertEqual(job.stage, "queued")
        self.assertIsNone(job.result)
        self.assertIsNone(job.error)
        self.assertEqual(job.warnings, [])

    def test_optional_scalar_is_null_and_array_is_empty(self):
        """02：可选标量省略返回 null，数组省略返回 []。"""
        payload = Job(job_id="job_1", type="plan").model_dump(mode="json")
        self.assertIsNone(payload["result"])
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(payload["status"], "queued")
        self.assertEqual(payload["type"], "plan")

    def test_success_and_error_are_exclusive_by_convention(self):
        ok = Job(
            job_id="job_2",
            type="garment_analysis",
            status="succeeded",
            stage="finished",
            result={"image_id": "img_1"},
        )
        self.assertIsNone(ok.error)
        bad = Job(
            job_id="job_3",
            type="garment_analysis",
            status="failed",
            stage="failed",
            error=JobError(code="UPSTREAM_FAILED", message="模型超时", retryable=True),
        )
        self.assertIsNone(bad.result)
        self.assertTrue(bad.error.retryable)

    def test_job_type_enum_covers_02(self):
        expected = {
            "garment_analysis",
            "inspiration_collection",
            "recommendation",
            "tryon",
            "memory_update",
            "plan",
        }
        self.assertEqual({item.value for item in JobType}, expected)

    def test_job_status_enum_order(self):
        self.assertEqual(
            [item.value for item in JobStatus],
            ["queued", "running", "succeeded", "failed"],
        )


class RequestValidationTests(unittest.TestCase):
    """02 的请求约束：校验必须发生在进入业务之前（422）。"""

    def _plan(self, days: int, max_items: int = 3):
        base = date(2026, 11, 25)
        return PlanCreateRequest(
            city="上海",
            days=[
                PlanDay(date=base + timedelta(days=index), scene="commute")
                for index in range(days)
            ],
            max_items=max_items,
        )

    def test_plan_days_between_1_and_7(self):
        self._plan(1)
        self._plan(7)
        with self.assertRaises(ValidationError):
            self._plan(0)
        with self.assertRaises(ValidationError):
            self._plan(8)

    def test_plan_max_items_at_least_1(self):
        with self.assertRaises(ValidationError):
            self._plan(1, max_items=0)

    def test_plan_scene_enum(self):
        with self.assertRaises(ValidationError):
            PlanDay(date=date(2026, 11, 25), scene="party")

    def test_unknown_request_field_rejected(self):
        with self.assertRaises(ValidationError):
            AnalyzeGarmentRequest(image_id="img_1", extra="x")

    def test_conversation_role_pattern(self):
        ConversationMessage(role="user", text="hi")
        with self.assertRaises(ValidationError):
            ConversationMessage(role="system", text="hi")

    def test_feedback_action_enum(self):
        FeedbackCreateRequest(outfit_id="outfit_1", action="like")
        with self.assertRaises(ValidationError):
            FeedbackCreateRequest(outfit_id="outfit_1", action="love")

    def test_create_garment_requires_full_tags(self):
        with self.assertRaises(ValidationError):
            CreateGarmentRequest(image_id="img_1", tags={"color": "white"})

    def test_assistant_route_requires_text(self):
        with self.assertRaises(ValidationError):
            AssistantRouteRequest(text="")


class DerivedModelTests(unittest.TestCase):
    """03 补的两个模型，以及天气的取值域。"""

    def test_profile_shape(self):
        profile = Profile()
        self.assertEqual(profile.version, 0)
        self.assertEqual(profile.learned_weights, {})
        self.assertEqual(profile.inspiration_image_urls, [])
        self.assertIsInstance(profile.explicit, Preferences)

    def test_weather_rain_probability_range(self):
        Weather(
            apparent_temp_c=20.0,
            rain_probability=0,
            wind_kph=1.0,
            fetched_at="2026-11-29T10:00:00+08:00",
        )
        with self.assertRaises(ValidationError):
            Weather(
                apparent_temp_c=20.0,
                rain_probability=101,
                wind_kph=1.0,
                fetched_at="2026-11-29T10:00:00+08:00",
            )

    def test_weather_accepts_datetime_and_serializes_iso(self):
        """推荐模块的 Weather 用 datetime，02 要求 ISO 8601 —— 两边都要成立。"""
        from datetime import datetime, timezone

        moment = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
        weather = Weather(
            apparent_temp_c=20.0, rain_probability=10, wind_kph=3.0, fetched_at=moment
        )
        self.assertEqual(weather.fetched_at, moment)
        payload = weather.model_dump(mode="json")
        self.assertIsInstance(payload["fetched_at"], str)
        self.assertIn("T", payload["fetched_at"])

        from_string = Weather(
            apparent_temp_c=20.0,
            rain_probability=10,
            wind_kph=3.0,
            fetched_at="2026-11-29T10:00:00Z",
        )
        self.assertEqual(from_string.fetched_at, moment)


class EnvelopeTests(unittest.TestCase):
    """02 的两种包装：成功 data，失败 error，都带 request_id。"""

    def test_success_envelope_roundtrip(self):
        job = Job(job_id="job_1", type="plan")
        payload = Envelope[Job](data=job, request_id="req_1").model_dump(mode="json")
        self.assertEqual(payload["request_id"], "req_1")
        self.assertEqual(payload["data"]["job_id"], "job_1")

    def test_error_envelope_shape(self):
        payload = (
            models.ErrorEnvelope(
                error=JobError(code="INVALID_IMAGE", message="图片无法解码"),
                request_id="req_2",
            ).model_dump(mode="json")
        )
        self.assertEqual(payload["error"]["code"], "INVALID_IMAGE")
        self.assertFalse(payload["error"]["retryable"])


class InternalContractTests(unittest.TestCase):
    """03 的内部交接结构：推荐编排、复核、上下文压缩、趋势。

    这些不在 02 的表格里，但 03 明确规定了形状，是唐睿彬 / 徐宇飞 / 刘博远之间
    的调用面。放在共享契约里，避免每个人各写一套（PR #2 的 schemas.py 就是这么来的）。
    """

    def test_compressed_context_shape(self):
        from app.shared.models import CompressedContext

        context = CompressedContext(
            scene="commute", preferences=["minimal"], constraints=["不要皮衣"], summary="..."
        )
        self.assertEqual(context.scene.value, "commute")
        self.assertEqual(context.constraints, ["不要皮衣"])
        self.assertEqual(CompressedContext().preferences, [])

    def test_recommendation_draft_max_two_outfits(self):
        from app.shared.models import OutfitDraft, RecommendationDraft

        draft = RecommendationDraft(
            outfits=[
                OutfitDraft(garment_ids=["g1", "g2"], reason="a"),
                OutfitDraft(garment_ids=["g3"], reason="b"),
            ]
        )
        self.assertEqual(len(draft.outfits), 2)
        with self.assertRaises(ValidationError):
            RecommendationDraft(
                outfits=[OutfitDraft(garment_ids=[f"g{i}"]) for i in range(3)]
            )

    def test_outfit_draft_requires_at_least_one_garment(self):
        from app.shared.models import OutfitDraft

        with self.assertRaises(ValidationError):
            OutfitDraft(garment_ids=[])

    def test_review_result_shape(self):
        from app.shared.models import ReviewIssue, ReviewResult

        passed = ReviewResult(passed=True)
        self.assertEqual(passed.issues, [])
        failed = ReviewResult(
            passed=False,
            issues=[ReviewIssue(garment_id="g_missing", reason="不在衣橱")],
        )
        self.assertFalse(failed.passed)
        self.assertEqual(failed.issues[0].garment_id, "g_missing")

    def test_trend_shape(self):
        from app.shared.models import Trend

        trend = Trend(summary="极简通勤", tags=["minimal"])
        self.assertIsNone(trend.image_url)
        self.assertIsNone(trend.source_url)

    def test_chat_message_alias_and_role_enum(self):
        from app.shared.models import ChatMessage, ConversationMessage, MessageRole

        self.assertIs(ChatMessage, ConversationMessage)
        message = ConversationMessage(role="user", text="帮我配一套")
        self.assertEqual(message.role, MessageRole.user)
        with self.assertRaises(ValidationError):
            ConversationMessage(role="system", text="hi")

    def test_new_models_are_exported(self):
        for name in (
            "MessageRole",
            "ChatMessage",
            "Trend",
            "CompressedContext",
            "OutfitDraft",
            "RecommendationDraft",
            "ReviewIssue",
            "ReviewResult",
        ):
            self.assertIn(name, models.__all__, name)
            self.assertTrue(hasattr(contracts, name), name)
            self.assertTrue(hasattr(schemas, name), name)


class AliasModuleTests(unittest.TestCase):
    """``app.shared`` / ``contracts`` / ``schemas`` 三个入口必须拿到同一批类。

    刘博远的桥接按 ``app.shared.models`` → ``contracts`` → ``schemas`` 顺序探测，
    任意一个缺失都会静默退回他本地的等价模型，联调时很难发现。
    """

    def test_aliases_are_identical_objects(self):
        for name in ("Inspiration", "Profile", "Tags", "Garment", "Job", "Image"):
            self.assertIs(getattr(contracts, name), getattr(models, name), name)
            self.assertIs(getattr(schemas, name), getattr(models, name), name)

    def test_02_models_all_present(self):
        required = [
            "Image",
            "Tags",
            "Garment",
            "Inspiration",
            "Preferences",
            "Outfit",
            "Recommendation",
            "Job",
        ]
        for name in required:
            self.assertIn(name, models.__all__, name)
            self.assertTrue(hasattr(models, name), name)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
