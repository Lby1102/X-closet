"""Deterministic v1 review rules.

The function in this module is intentionally small and side-effect free apart
from querying the configured, user-scoped confirmed-wardrobe adapter.  Image
and vision-model review can be added behind the same result model later; the
current contract does not contain an image input for that stage.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .wardrobe import load_confirmed_wardrobe


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    garment_id: str
    reason: str


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    issues: list[ReviewIssue] = Field(default_factory=list)


class _OutfitDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    garment_ids: list[str] = Field(min_length=1)
    reason: str


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outfits: list[_OutfitDraft] = Field(min_length=1)


class _Weather(BaseModel):
    model_config = ConfigDict(extra="allow")

    apparent_temp_c: float
    rain_probability: float = Field(ge=0, le=100)
    wind_kph: float = Field(ge=0)


class _ExplicitProfile(BaseModel):
    model_config = ConfigDict(extra="allow")

    liked_styles: list[str] = Field(default_factory=list)
    avoid_tags: list[str] = Field(default_factory=list)


class _Profile(BaseModel):
    model_config = ConfigDict(extra="allow")

    explicit: _ExplicitProfile = Field(default_factory=_ExplicitProfile)


_MISSING_GARMENT = "当前用户的已确认衣橱中没有这件单品，请从该衣橱选择替代单品。"


def _as_mapping(value: Any, *, label: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump()
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, Mapping):
            return dumped
    raise TypeError(f"{label} must be a mapping or Pydantic model")


def _tokens(value: Any) -> list[str]:
    """Normalize a tag or a string/list compatibility value to casefolded text."""

    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip().casefold()] if value.strip() else []
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray, Mapping)):
        result: list[str] = []
        for item in value:
            result.extend(_tokens(item))
        return result
    text = str(value).strip()
    return [text.casefold()] if text else []


def _garment_tags(garment: Mapping[str, Any], garment_id: str) -> Mapping[str, Any]:
    raw_tags = garment.get("tags", {})
    try:
        return _as_mapping(raw_tags, label=f"tags for {garment_id}")
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _garment_index(records: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    by_id: dict[str, Mapping[str, Any]] = {}
    for index, record in enumerate(records):
        garment = _as_mapping(record, label=f"confirmed wardrobe item {index}")
        garment_id = str(garment.get("garment_id", "")).strip()
        if not garment_id:
            raise ValueError(f"confirmed wardrobe item {index} has no garment_id")
        if garment_id in by_id:
            raise ValueError(f"confirmed wardrobe contains duplicate garment_id {garment_id!r}")
        by_id[garment_id] = garment
    return by_id


def _tag_values(tags: Mapping[str, Any]) -> set[str]:
    values: set[str] = set()
    for key in ("category", "color", "pattern", "fit", "warmth", "style_tags"):
        values.update(_tokens(tags.get(key)))
    return values


def _weather_reasons(tags: Mapping[str, Any], weather: _Weather) -> list[str]:
    """Return only conflicts supported by explicit v1 tag fields.

    The v1 fixture does not define waterproofness, so rain is checked only when
    a garment explicitly carries a ``waterproof``/``water_resistant`` boolean.
    This avoids treating a missing field as a fact about the garment.
    """

    reasons: list[str] = []
    category = _tokens(tags.get("category"))
    warmth = _tokens(tags.get("warmth"))
    if weather.apparent_temp_c >= 25 and "warm" in warmth:
        reasons.append("这件单品保暖程度偏高，不适合当前晴热天气，请选择更轻薄的单品。")
    if weather.apparent_temp_c <= 10 and "light" in warmth and any(
        item in category for item in ("top", "bottom", "dress", "outerwear")
    ):
        reasons.append("这件单品保暖程度不足，不适合当前低温天气，请选择更保暖的单品。")

    rain = weather.rain_probability / 100 if weather.rain_probability > 1 else weather.rain_probability
    waterproof = tags.get("waterproof", tags.get("water_resistant"))
    if rain >= 0.6 and waterproof is False:
        reasons.append("这件单品明确不防水，不适合当前降雨天气，请选择防水单品。")
    return reasons


def _add_reason(issues: dict[str, list[str]], garment_id: str, reason: str) -> None:
    reasons = issues.setdefault(garment_id, [])
    if reason not in reasons:
        reasons.append(reason)


async def check(
    user_id: str,
    draft: Mapping[str, Any] | BaseModel,
    weather: Mapping[str, Any] | BaseModel,
    profile: Mapping[str, Any] | BaseModel,
) -> ReviewResult:
    """Review an unsaved recommendation draft for one user's wardrobe.

    The public signature is exactly the v1 contract.  Confirmed garments are
    loaded internally by the configured user-scoped adapter, never supplied as
    a fifth argument.
    """

    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")

    draft_model = _Draft.model_validate(_as_mapping(draft, label="draft"))
    weather_model = _Weather.model_validate(_as_mapping(weather, label="weather"))
    profile_model = _Profile.model_validate(_as_mapping(profile, label="profile"))
    confirmed = _garment_index(await load_confirmed_wardrobe(user_id))
    avoid_tags = set(_tokens(profile_model.explicit.avoid_tags))
    issues: dict[str, list[str]] = {}

    for outfit in draft_model.outfits:
        for garment_id in outfit.garment_ids:
            if garment_id not in confirmed:
                _add_reason(issues, garment_id, _MISSING_GARMENT)
                continue

            tags = _garment_tags(confirmed[garment_id], garment_id)
            matched_avoids = sorted(avoid_tags.intersection(_tag_values(tags)))
            for tag in matched_avoids:
                _add_reason(issues, garment_id, f"这件单品包含用户明确避开的标签“{tag}”。")
            for reason in _weather_reasons(tags, weather_model):
                _add_reason(issues, garment_id, reason)

    result_issues = [ReviewIssue(garment_id=garment_id, reason="；".join(reasons)) for garment_id, reasons in issues.items()]
    return ReviewResult(passed=not result_issues, issues=result_issues)
