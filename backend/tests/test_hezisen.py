"""何梓森模块的契约与行为测试（02 / 03 / 04）。

覆盖：
    * 基础偏好：默认空、读写往返、按用户隔离、整体替换（02）
    * 反馈业务：搭配不存在 404、创建记忆 Job、幂等去重、无幂等键也能入库（03）
    * 意图路由：缺条件补问、关键词分发、模型路径（注入分类器验证 Pydantic 解析链路，05）
    * 固定 JSON 样例与共享模型一致（01 契约阶段：何梓森整理固定样例）
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.hezisen import routing
from app.shared.models import (
    AssistantAction,
    AssistantRouteRequest,
    AssistantRouteResponse,
    FeedbackCreateRequest,
    FeedbackCreated,
    Preferences,
    PreferencesUpdateRequest,
)
from tests.support import HEADERS, app_client, headers, seed_wardrobe, submit, wait_job

API = "/api/v1"

SAMPLES = Path(__file__).parent / "samples" / "hezisen"
SAMPLE_CHECKS = [
    ("preferences_put_request.json", PreferencesUpdateRequest),
    ("preferences_response.json", Preferences),
    ("feedback_request.json", FeedbackCreateRequest),
    ("feedback_response.json", FeedbackCreated),
    ("route_request_clarify.json", AssistantRouteRequest),
    ("route_response_clarify.json", AssistantRouteResponse),
    ("route_request_recommend.json", AssistantRouteRequest),
    ("route_response_recommend.json", AssistantRouteResponse),
]


# --------------------------------------------------------------------------- #
# 基础偏好
# --------------------------------------------------------------------------- #
def test_preferences_default_is_empty():
    with app_client() as (client, _):
        data = client.get(f"{API}/preferences", headers=HEADERS).json()["data"]
        assert data == {"liked_styles": [], "avoid_tags": []}


def test_preferences_roundtrip():
    with app_client() as (client, _):
        payload = {"liked_styles": ["通勤", "极简"], "avoid_tags": ["荧光色"]}
        put = client.put(f"{API}/preferences", headers=HEADERS, json=payload)
        assert put.status_code == 200, put.text
        assert put.json()["data"] == payload
        got = client.get(f"{API}/preferences", headers=HEADERS).json()["data"]
        assert got == payload


def test_preferences_isolated_per_user():
    with app_client() as (client, _):
        client.put(
            f"{API}/preferences",
            headers=headers("u_1"),
            json={"liked_styles": ["u1-style"], "avoid_tags": []},
        )
        other = client.get(f"{API}/preferences", headers=headers("u_2")).json()["data"]
        assert other == {"liked_styles": [], "avoid_tags": []}


def test_preferences_put_is_full_replace():
    with app_client() as (client, _):
        client.put(
            f"{API}/preferences", headers=HEADERS,
            json={"liked_styles": ["a", "b"], "avoid_tags": ["x"]},
        )
        client.put(
            f"{API}/preferences", headers=HEADERS,
            json={"liked_styles": ["c"], "avoid_tags": []},
        )
        got = client.get(f"{API}/preferences", headers=HEADERS).json()["data"]
        assert got == {"liked_styles": ["c"], "avoid_tags": []}


# --------------------------------------------------------------------------- #
# 反馈业务
# --------------------------------------------------------------------------- #
def _saved_outfit_id(client: Any) -> str:
    """跑通一次推荐（Mock 持久化），拿到一个已保存的 outfit_id。"""
    seed_wardrobe(client)
    job_id = submit(
        client,
        f"{API}/recommendations",
        {"city": "上海", "date": "2026-12-01", "scene": "commute"},
        key="rec-for-feedback",
    ).json()["data"]["job_id"]
    job = wait_job(client, job_id)
    assert job["status"] == "succeeded", job
    rec_id = job["result"]["recommendation_id"]
    rec = client.get(f"{API}/recommendations/{rec_id}", headers=HEADERS).json()["data"]
    return rec["outfits"][0]["outfit_id"]


def _idem(key: str) -> dict[str, str]:
    return headers("u_1", **{"Idempotency-Key": key})


def test_feedback_unknown_outfit_is_404():
    with app_client() as (client, _):
        resp = client.post(
            f"{API}/feedback", headers=_idem("fb-no-outfit"),
            json={"outfit_id": "outfit_missing", "action": "like"},
        )
        assert resp.status_code == 404


def test_feedback_creates_memory_job_and_bumps_version():
    with app_client() as (client, _):
        outfit_id = _saved_outfit_id(client)
        resp = client.post(
            f"{API}/feedback", headers=_idem("fb-like-1"),
            json={"outfit_id": outfit_id, "action": "like", "reason": "合身"},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()["data"]
        assert body["feedback_id"]
        assert body["memory_job_id"]
        mem = wait_job(client, body["memory_job_id"])
        assert mem["status"] == "succeeded", mem
        assert mem["result"]["profile_version"] >= 1


def test_feedback_idempotent_same_key_records_once():
    with app_client() as (client, _):
        outfit_id = _saved_outfit_id(client)
        payload = {"outfit_id": outfit_id, "action": "like"}
        first = client.post(f"{API}/feedback", headers=_idem("fb-same"), json=payload).json()["data"]
        second = client.post(f"{API}/feedback", headers=_idem("fb-same"), json=payload).json()["data"]
        assert second["feedback_id"] == first["feedback_id"]
        assert second["memory_job_id"] == first["memory_job_id"]


def test_feedback_different_keys_create_different_records():
    with app_client() as (client, _):
        outfit_id = _saved_outfit_id(client)
        a = client.post(f"{API}/feedback", headers=_idem("fb-a"),
                        json={"outfit_id": outfit_id, "action": "like"}).json()["data"]
        b = client.post(f"{API}/feedback", headers=_idem("fb-b"),
                        json={"outfit_id": outfit_id, "action": "dislike"}).json()["data"]
        assert a["feedback_id"] != b["feedback_id"]


def test_feedback_without_idempotency_key_still_works():
    with app_client() as (client, _):
        outfit_id = _saved_outfit_id(client)
        resp = client.post(
            f"{API}/feedback", headers=HEADERS,
            json={"outfit_id": outfit_id, "action": "dislike"},
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["data"]["feedback_id"]


def test_feedback_records_style_tags_from_outfit_garments():
    """03：反馈必须带搭配的 style_tags，memory.update 才能按标签计权。"""
    from app.db.models import FeedbackRow

    with app_client() as (client, application):
        outfit_id = _saved_outfit_id(client)
        resp = client.post(
            f"{API}/feedback", headers=_idem("fb-style-tags"),
            json={"outfit_id": outfit_id, "action": "like"},
        )
        assert resp.status_code == 201, resp.text
        feedback_id = resp.json()["data"]["feedback_id"]

        with application.state.services.db.session() as session:
            row = session.get(FeedbackRow, feedback_id)
            assert row is not None
            assert row.style_tags, "反馈未记录 style_tags，memory.update 计权会全为 0"
            assert set(row.style_tags) <= {"style0", "style1"}


# --------------------------------------------------------------------------- #
# 意图路由：关键词路径（无模型密钥时自动回退）
# --------------------------------------------------------------------------- #
def test_route_clarifies_when_context_missing():
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "帮我推荐一下"}
        ).json()["data"]
        assert data["action"] == "clarify"
        assert "city" in data["missing_fields"]
        assert data["question"]


def test_route_dispatches_recommend_with_context():
    with app_client() as (client, _):
        data = client.post(f"{API}/assistant/route", headers=HEADERS, json={
            "text": "帮我推荐一下",
            "context": {"city": "上海", "date": "2026-12-01", "scene": "commute"},
        }).json()["data"]
        assert data["action"] == "recommend"
        assert data["missing_fields"] == []
        assert data["question"] is None


def test_route_dispatches_wardrobe():
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "我想录入一件衣服"}
        ).json()["data"]
        assert data["action"] == "wardrobe"
        assert data["missing_fields"] == []
        assert data["question"] is None


def test_route_plan_clarifies_without_city_date():
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "帮我规划出差行程"}
        ).json()["data"]
        assert data["action"] == "clarify"
        assert "city" in data["missing_fields"]
        assert "date" in data["missing_fields"]


def test_route_tryon_clarifies_without_outfit():
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "我想试穿"}
        ).json()["data"]
        assert data["action"] == "clarify"
        assert "outfit_id" in data["missing_fields"]


def test_route_unknown_text_clarifies():
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "今天天气怎么样"}
        ).json()["data"]
        assert data["action"] == "clarify"
        assert data["missing_fields"] == []
        assert data["question"]


# --------------------------------------------------------------------------- #
# 意图路由：模型路径（注入分类器，验证 Pydantic 解析 → 必填规则 → 返回结构）
# --------------------------------------------------------------------------- #
def test_route_uses_injected_classifier_and_merges_args(monkeypatch):
    async def _fake_classify(text, context, settings):
        return AssistantAction.recommend, {
            "city": "上海", "date": "2026-12-02", "scene": "business",
        }

    monkeypatch.setattr(routing, "classify", _fake_classify)
    with app_client() as (client, _):
        data = client.post(
            f"{API}/assistant/route", headers=HEADERS, json={"text": "明天上海见客户穿什么"}
        ).json()["data"]
    assert data["action"] == "recommend"
    assert data["missing_fields"] == []
    assert data["question"] is None
    assert data["arguments"]["city"] == "上海"
    assert data["arguments"]["scene"] == "business"


# --------------------------------------------------------------------------- #
# 纯函数单元：关键词 / 缺字段 / 补问文案
# --------------------------------------------------------------------------- #
def test_keyword_action_matches_priority():
    assert routing.keyword_action("帮我试穿") is AssistantAction.tryon
    # 「推荐」先于「搭配」命中，都属 recommend
    assert routing.keyword_action("推荐搭配") is AssistantAction.recommend
    assert routing.keyword_action("我要看衣橱") is AssistantAction.wardrobe
    assert routing.keyword_action("规划出差") is AssistantAction.plan
    assert routing.keyword_action("随便聊聊") is AssistantAction.clarify


def test_missing_fields_and_question_text():
    assert routing.missing_fields_for(AssistantAction.recommend, {}) == [
        "city", "date", "scene",
    ]
    assert routing.missing_fields_for(
        AssistantAction.plan, {"city": "上海", "date": "2026-12-01"}
    ) == []
    assert routing.missing_fields_for(AssistantAction.wardrobe, {}) == []
    question = routing.question_for(AssistantAction.recommend, ["city", "date"])
    assert "城市" in question and "日期" in question


# --------------------------------------------------------------------------- #
# 固定 JSON 样例必须始终与共享模型一致（01：何梓森整理固定样例）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("filename,model", SAMPLE_CHECKS)
def test_fixed_samples_match_contract(filename: str, model: type):
    raw = json.loads((SAMPLES / filename).read_text(encoding="utf-8"))
    model.model_validate(raw)
