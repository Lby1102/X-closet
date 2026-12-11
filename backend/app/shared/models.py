"""X Closet v1 共享契约：02 / 03 的唯一真源。

约定（来自 02）：
    * 所有路径以 ``/api/v1`` 开头，ID 均为 string；
    * 星号必填，问号可选；日期与天气按 Asia/Shanghai 展示，存储用 UTC；
    * 成功 ``{"data": ..., "request_id": ...}``，失败 ``{"error": {...}, "request_id": ...}``；
    * 可选标量省略返回 ``null``，数组省略返回 ``[]``。

本文件是全组唯一的类型来源：
    * FastAPI 从这里取 ``response_model``，``/openapi.json`` 与 ``/docs`` 自动生成；
    * 刘博远的 ``app.liuboyuan`` 通过 ``shared_contract("Inspiration")`` 等入口自动切换到
      本文件的同名模型（见 ``app/liuboyuan/inspirations.py`` 的桥接实现）；
    * 提供方修改字段时，同步改这里 —— 其他模块不需要各自再定义一遍。

字段与 02 逐字一致；03 才出现但 02 未定义的 ``Profile`` / ``Candidate`` / ``Weather``
也收在这里，避免各人各写一套。
"""

from __future__ import annotations

from datetime import date as DateType
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "API_PREFIX",
    "CONTRACT_VERSION",
    "AnalyzeGarmentRequest",
    "AssistantAction",
    "AssistantContext",
    "AssistantRouteRequest",
    "AssistantRouteResponse",
    "Candidate",
    "Category",
    "ChatMessage",
    "CollectInspirationsRequest",
    "CollectResult",
    "CompressedContext",
    "ConversationMessage",
    "CreateGarmentRequest",
    "CreateInspirationRequest",
    "Envelope",
    "ErrorEnvelope",
    "FeedbackAction",
    "FeedbackCreateRequest",
    "FeedbackCreated",
    "Garment",
    "GarmentAnalysisResult",
    "Image",
    "Inspiration",
    "Items",
    "Job",
    "JobError",
    "JobStatus",
    "JobType",
    "MemoryUpdateResult",
    "MessageRole",
    "Outfit",
    "OutfitDraft",
    "PlanCreateRequest",
    "PlanDay",
    "PlanDayResult",
    "PlanResult",
    "Preferences",
    "PreferencesUpdateRequest",
    "Profile",
    "Recommendation",
    "RecommendationCreateRequest",
    "RecommendationDraft",
    "ReviewIssue",
    "ReviewResult",
    "Scene",
    "Season",
    "Tags",
    "Trend",
    "TryOnCreateRequest",
    "TryOnResult",
    "UpdateGarmentRequest",
    "Warmth",
    "Weather",
]

API_PREFIX = "/api/v1"
CONTRACT_VERSION = "v1"


# --------------------------------------------------------------------------- #
# 枚举：取值与 02 表格中的枚举列逐字一致
# --------------------------------------------------------------------------- #
class Category(str, Enum):
    """02 · Tags.category"""

    top = "top"
    bottom = "bottom"
    dress = "dress"
    shoes = "shoes"
    outerwear = "outerwear"


class Warmth(str, Enum):
    """02 · Tags.warmth"""

    light = "light"
    medium = "medium"
    warm = "warm"


class Scene(str, Enum):
    """02 · scene 的取值（推荐与多日规划共用）"""

    commute = "commute"
    casual = "casual"
    business = "business"


class Season(str, Enum):
    """02 · inspirations:collect 的 season"""

    spring = "spring"
    summer = "summer"
    autumn = "autumn"
    winter = "winter"


class JobType(str, Enum):
    """02 · Job.type"""

    garment_analysis = "garment_analysis"
    inspiration_collection = "inspiration_collection"
    recommendation = "recommendation"
    tryon = "tryon"
    memory_update = "memory_update"
    plan = "plan"


class JobStatus(str, Enum):
    """02 · Job.status：依次为 queued、running、succeeded 或 failed"""

    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class FeedbackAction(str, Enum):
    """02 · POST /feedback 的 action"""

    like = "like"
    dislike = "dislike"


class AssistantAction(str, Enum):
    """02 · POST /assistant/route 的 action"""

    wardrobe = "wardrobe"
    recommend = "recommend"
    tryon = "tryon"
    plan = "plan"
    clarify = "clarify"


class MessageRole(str, Enum):
    """02 · messages 的 role：user | assistant"""

    user = "user"
    assistant = "assistant"


# --------------------------------------------------------------------------- #
# 基类
# --------------------------------------------------------------------------- #
class _Model(BaseModel):
    """数据模型：容忍多余字段，便于契约演进时不打断调用方。"""

    model_config = ConfigDict(extra="ignore", use_enum_values=False)


class _Request(BaseModel):
    """请求模型：拒绝未知字段（02 的 422「字段无效」）。"""

    model_config = ConfigDict(extra="forbid", use_enum_values=False)


# --------------------------------------------------------------------------- #
# 02 · 共享数据结构
# --------------------------------------------------------------------------- #
class Image(_Model):
    """02 · Image：``image_id:string；image_url:string``。

    ``media_type`` / ``size_bytes`` 是本团队约定的**兼容扩展**（刘博远 ``images.Image``
    同样带这两个字段），不参与 02 的必填校验。
    """

    image_id: str
    image_url: str
    media_type: str = "image/jpeg"
    size_bytes: int = 0


class Tags(_Model):
    """02 · Tags：category*；color*；pattern?；fit?；warmth?；style_tags?。

    用 ``extra="forbid"`` 与刘博远 ``recognition.Tags`` 保持一致：写错标签键要 422。
    """

    model_config = ConfigDict(extra="forbid", use_enum_values=False)

    category: Category
    color: str = Field(min_length=1)
    pattern: str | None = None
    fit: str | None = None
    warmth: Warmth | None = None
    style_tags: list[str] = Field(default_factory=list)


class Garment(_Model):
    """02 · Garment：列表只返回用户已确认入库的单品。"""

    garment_id: str
    image_id: str
    image_url: str
    tags: Tags


class Inspiration(_Model):
    """02 · Inspiration：source_url 允许 null。"""

    inspiration_id: str
    image_id: str
    image_url: str
    tags: list[str] = Field(default_factory=list)
    source_url: str | None = None


class Preferences(_Model):
    """02 · Preferences：用户明确禁忌优先于学习到的偏好。"""

    liked_styles: list[str] = Field(default_factory=list)
    avoid_tags: list[str] = Field(default_factory=list)


class Outfit(_Model):
    """02 · Outfit。"""

    outfit_id: str
    garment_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class Recommendation(_Model):
    """02 · Recommendation：默认给两套。"""

    recommendation_id: str
    outfits: list[Outfit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class JobError(_Model):
    """02 · Job.error：包含 code、message、retryable。"""

    code: str
    message: str
    retryable: bool = False


class Job(_Model):
    """02 · Job。

    * ``stage`` 表示执行步骤；
    * 成功时 ``result`` 有值且 ``error = null``，失败时相反；
    * 查询失败的 Job 仍返回 200（读 ``error``）。
    """

    job_id: str
    type: JobType
    status: JobStatus = JobStatus.queued
    stage: str = "queued"
    result: dict[str, Any] | None = None
    error: JobError | None = None
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 03 · 02 未定义但被内部接口引用的模型
# --------------------------------------------------------------------------- #
class Profile(_Model):
    """03 · Profile：explicit(Preferences) + learned_weights + 喜好图 + version。"""

    explicit: Preferences = Field(default_factory=Preferences)
    learned_weights: dict[str, float] = Field(default_factory=dict)
    inspiration_image_urls: list[str] = Field(default_factory=list)
    version: int = 0


class Candidate(_Model):
    """03 · Candidate：以图搜衣的召回项（garment_id、image_url、score）。"""

    garment_id: str
    image_url: str
    score: float


class Weather(_Model):
    """03 · 天气工具输出：体感温度、降雨概率、风速、获取时间。

    前四个字段是 03 明文要求；``city`` / ``date`` 是扩展字段，用于把天气快照
    随推荐/规划结果一起存库（03：「结果使用的天气快照随推荐存 SQL」）。

    ``fetched_at`` 用 ``datetime`` 承接（推荐模块的 Weather 模型也是 datetime），
    但序列化到 JSON 时是 **ISO 8601 字符串**（02 的要求），两边都不吃亏。
    """

    apparent_temp_c: float
    rain_probability: int = Field(ge=0, le=100)
    wind_kph: float = Field(ge=0)
    fetched_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    city: str | None = None
    date: DateType | None = None

    @field_validator("fetched_at", mode="before")
    @classmethod
    def _parse_fetched_at(cls, value: Any) -> Any:
        """接受 ISO 8601 字符串或 datetime，统一成带时区的 datetime。"""
        if value is None:
            return datetime.now(timezone.utc)
        if isinstance(value, str):
            text = value.strip().replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class Trend(_Model):
    """03 · 趋势检索返回的案例：含图片、摘要与来源。"""

    summary: str
    image_url: str | None = None
    source_url: str | None = None
    tags: list[str] = Field(default_factory=list)


class CompressedContext(_Model):
    """03 · ``context.compress(messages)`` 的返回：场景、偏好、约束、摘要。

    图片、天气与单品 ID **不**走压缩，单独按结构化字段传递（03 明文要求）。
    """

    scene: Scene | None = None
    preferences: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    summary: str = ""


class OutfitDraft(_Model):
    """03 · 复核前的搭配草案（尚未保存，因此没有 outfit_id）。"""

    garment_ids: list[str] = Field(min_length=1)
    reason: str = ""


class RecommendationDraft(_Model):
    """03 · ``stylist.propose(...)`` 的返回：草案最多两套（02：默认给两套）。"""

    outfits: list[OutfitDraft] = Field(default_factory=list, max_length=2)


class ReviewIssue(_Model):
    """03 · 复核问题：指出具体单品与原因，供生成模块按 issues 修订。"""

    garment_id: str
    reason: str


class ReviewResult(_Model):
    """03 · ``review.check(...)`` 的返回：``{passed: bool, issues: [...]}``。"""

    passed: bool
    issues: list[ReviewIssue] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 02 · 请求体
# --------------------------------------------------------------------------- #
class AnalyzeGarmentRequest(_Request):
    """POST /garments:analyze"""

    image_id: str


class CreateGarmentRequest(_Request):
    """POST /garments"""

    image_id: str
    tags: Tags


class UpdateGarmentRequest(_Request):
    """PATCH /garments/{garment_id}：提交完整标签"""

    tags: Tags


class PreferencesUpdateRequest(_Request):
    """PUT /preferences"""

    liked_styles: list[str]
    avoid_tags: list[str]


class CreateInspirationRequest(_Request):
    """POST /inspirations"""

    image_id: str
    tags: list[str] | None = None
    source_url: str | None = None


class CollectInspirationsRequest(_Request):
    """POST /inspirations:collect"""

    style: str = Field(min_length=1)
    season: Season | None = None


class ConversationMessage(_Request):
    """02 · messages 的一项：role=user | assistant，text:string。"""

    role: MessageRole
    text: str = Field(min_length=1)


#: 兼容别名：推荐模块内部习惯把 messages 的项叫 ``ChatMessage``
ChatMessage = ConversationMessage


class RecommendationCreateRequest(_Request):
    """POST /recommendations"""

    city: str = Field(min_length=1)
    date: DateType
    scene: Scene
    request: str | None = None
    reference_image_id: str | None = None
    messages: list[ConversationMessage] | None = None


class TryOnCreateRequest(_Request):
    """POST /tryons：garment_id 必须出现在 outfit_id 中（由试穿模块校验）。"""

    person_image_id: str
    outfit_id: str
    garment_id: str


class FeedbackCreateRequest(_Request):
    """POST /feedback"""

    outfit_id: str
    action: FeedbackAction
    reason: str | None = None


class PlanDay(_Request):
    """POST /plans · days 的每一项"""

    date: DateType
    scene: Scene


class PlanCreateRequest(_Request):
    """POST /plans：days 1 至 7 项，max_items 至少 1。"""

    city: str = Field(min_length=1)
    days: list[PlanDay] = Field(min_length=1, max_length=7)
    max_items: int = Field(ge=1)


class AssistantContext(_Request):
    """POST /assistant/route · context"""

    city: str | None = None
    date: DateType | None = None
    scene: Scene | None = None


class AssistantRouteRequest(_Request):
    """POST /assistant/route"""

    text: str = Field(min_length=1)
    image_ids: list[str] | None = None
    context: AssistantContext | None = None


# --------------------------------------------------------------------------- #
# 02 · 任务结果与响应体
# --------------------------------------------------------------------------- #
class GarmentAnalysisResult(_Model):
    """POST /garments:analyze 成功时的 Job.result"""

    image_id: str
    tags: Tags


class CollectResult(_Model):
    """POST /inspirations:collect 成功时的 Job.result"""

    added_count: int


class MemoryUpdateResult(_Model):
    """记忆更新任务成功时的 Job.result"""

    profile_version: int


class TryOnResult(_Model):
    """POST /tryons 成功时的 Job.result"""

    tryon_id: str
    image_id: str
    image_url: str


class FeedbackCreated(_Model):
    """POST /feedback 的 201 返回"""

    feedback_id: str
    memory_job_id: str


class AssistantRouteResponse(_Model):
    """POST /assistant/route 的返回；字段沿用目标接口。"""

    action: AssistantAction
    arguments: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    question: str | None = None


class PlanDayResult(_Model):
    """POST /plans 成功时 days 的一项"""

    date: DateType
    outfit: Outfit


class PlanResult(_Model):
    """POST /plans 成功时的 Job.result"""

    plan_id: str
    days: list[PlanDayResult] = Field(default_factory=list)
    packing_garment_ids: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 响应包装：/openapi.json 里所有端点都用这两个泛型
# --------------------------------------------------------------------------- #
T = TypeVar("T")


class Items(_Model, Generic[T]):
    """列表返回：``{items: [...]}``（02 的 GET /garments、GET /inspirations）。"""

    items: list[T] = Field(default_factory=list)


class Envelope(_Model, Generic[T]):
    """成功包装：``{"data": ..., "request_id": ...}``。"""

    data: T
    request_id: str


class ErrorEnvelope(_Model):
    """失败包装：``{"error": {...}, "request_id": ...}``。"""

    error: JobError
    request_id: str
