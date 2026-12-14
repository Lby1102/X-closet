"""中文参数抽取与意图路由（``app.hezisen.nlu`` / ``routing``）。

对应 P1「改善自然语言理解」：用户说清城市、日期和场景后不应再被追问。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import support
from app.hezisen import nlu, routing
from app.shared.models import AssistantAction

API = "/api/v1"
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))  # 周一


# --------------------------------------------------------------------------- #
# 城市
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("明天上海见客户穿什么", "上海"),
        ("帮我规划去杭州出差三天", "杭州"),
        ("从上海到广州出差，最多带4件", "广州"),   # 取目的地
        ("下周三北京通勤怎么穿", "北京"),
        ("我在深圳上班，今天穿什么", "深圳"),
        ("去苏州市出差", "苏州"),
    ],
)
def test_extract_city(text, expected):
    assert nlu.extract_city(text) == expected


@pytest.mark.parametrize(
    "text",
    ["帮我推荐一下", "今天天气怎么样", "在公司上班穿什么", "帮我规划出差行程", "随便聊聊"],
)
def test_extract_city_rejects_non_places(text):
    assert nlu.extract_city(text) is None


# --------------------------------------------------------------------------- #
# 日期
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("今天穿什么", "2026-12-14"),
        ("明天的通勤穿搭", "2026-12-15"),
        ("后天见客户", "2026-12-16"),
        ("大后天要走亲戚", "2026-12-17"),
        ("3天后出发", "2026-12-17"),
        ("三天后出发", "2026-12-17"),
        ("下周一北京通勤", "2026-12-21"),
        ("周三开会", "2026-12-16"),
        ("周五面试", "2026-12-18"),          # 本周五还没到
        ("周末逛街", "2026-12-19"),
        ("2026-12-25 成都 casual", "2026-12-25"),
        ("12月20日深圳商务面试", "2026-12-20"),
        ("12/30 年会", "2026-12-30"),
    ],
)
def test_extract_date(text, expected):
    assert nlu.extract_date(text, now=NOW) == expected


def test_extract_date_returns_none_without_time_expression():
    assert nlu.extract_date("帮我推荐一下", now=NOW) is None


def test_extract_duration_does_not_confuse_point_in_time():
    assert nlu.extract_duration_days("去杭州出差三天") == 3
    assert nlu.extract_duration_days("一周的行程") == 7
    # 「三天后」是时点，不是时长
    assert nlu.extract_duration_days("三天后出发") is None


# --------------------------------------------------------------------------- #
# 场景与其它参数
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("明天上海见客户穿什么", "business"),
        ("北京面试穿什么", "business"),
        ("去杭州出差三天", "business"),
        ("上班通勤怎么穿", "commute"),
        ("周末杭州逛街", "casual"),
        ("约会穿什么好", "casual"),
    ],
)
def test_extract_scene(text, expected):
    assert nlu.extract_scene(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("最多带4件", 4),
        ("行李不超过 5 件", 5),
        ("上限三件", 3),
        ("帮我搭配一件白色上衣", None),   # 不是上限表述，不能误抽
    ],
)
def test_extract_max_items(text, expected):
    assert nlu.extract_max_items(text) == expected


def test_extract_arguments_combines_fields():
    assert nlu.extract_arguments("下周一北京通勤怎么穿", now=NOW) == {
        "city": "北京",
        "date": "2026-12-21",
        "scene": "commute",
    }


# --------------------------------------------------------------------------- #
# 关键词优先级（修掉「面试穿什么」被当成试穿）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("帮我试穿", AssistantAction.tryon),
        ("推荐搭配", AssistantAction.recommend),
        ("我要看衣橱", AssistantAction.wardrobe),
        ("规划出差", AssistantAction.plan),
        ("随便聊聊", AssistantAction.clarify),
        ("面试穿什么", AssistantAction.recommend),   # 不是 tryon
        ("帮我规划出差的穿搭", AssistantAction.plan),
    ],
)
def test_keyword_action_priority(text, expected):
    assert routing.keyword_action(text) is expected


# --------------------------------------------------------------------------- #
# HTTP：说清了条件就不再追问
# --------------------------------------------------------------------------- #
def _route(client, text: str, context: dict | None = None) -> dict:
    payload: dict = {"text": text}
    if context:
        payload["context"] = context
    response = client.post(f"{API}/assistant/route", headers=support.headers(), json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_route_offline_no_longer_reasks_complete_request():
    """没有配置文本模型密钥时，也要能从中文句子里补齐参数。"""
    with support.app_client(route_keyword_only=True) as (client, _):
        data = _route(client, "明天上海见客户穿什么")
        assert data["action"] == "recommend"
        assert data["missing_fields"] == []
        assert data["question"] is None
        assert data["arguments"]["city"] == "上海"
        assert data["arguments"]["scene"] == "business"
        assert data["arguments"]["date"]


def test_route_clarifies_only_what_is_missing():
    with support.app_client(route_keyword_only=True) as (client, _):
        data = _route(client, "北京面试穿什么")
        assert data["action"] == "clarify"
        assert data["missing_fields"] == ["date"]
        # 已经说过的城市和场景先复述一遍，只追问真正缺的日期
        assert data["question"] == "已记下城市、场景，请再告诉我日期。"


def test_route_plan_uses_extracted_duration_and_defaults_packing_limit():
    with support.app_client(route_keyword_only=True) as (client, _):
        data = _route(client, "帮我规划去杭州出差三天")
        assert data["action"] == "plan"
        assert data["missing_fields"] == []
        days = data["arguments"]["days"]
        assert len(days) == 3
        assert all(day["scene"] == "business" for day in days)
        assert data["arguments"]["max_items"] == 5
        assert data["arguments"]["city"] == "杭州"


def test_route_still_asks_when_information_really_missing():
    with support.app_client(route_keyword_only=True) as (client, _):
        data = _route(client, "帮我推荐一下")
        assert data["action"] == "clarify"
        assert set(data["missing_fields"]) == {"city", "date", "scene"}


def test_question_for_echoes_known_fields():
    question = routing.question_for(
        AssistantAction.recommend, ["date"], {"city": "北京", "scene": "business"}
    )
    # 复述已知字段，只问缺的那一个
    assert question == "已记下城市、场景，请再告诉我日期。"
    # 没有任何已知字段时保持原来的问法（02 契约要求的补问文案）
    assert routing.question_for(AssistantAction.recommend, ["city", "date"]) == "请问城市、日期是？"
