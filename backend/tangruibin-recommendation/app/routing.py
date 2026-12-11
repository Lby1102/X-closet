from __future__ import annotations

import os
import re
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.schemas import (AssistantAction, AssistantRouteRequest, AssistantRouteResponse,
                         Scene)


_CITY_NAMES = ("上海", "北京", "广州", "深圳", "杭州", "南京", "成都", "武汉", "西安", "天津", "重庆")
_SCENES = {"通勤": Scene.commute, "上班": Scene.commute, "休闲": Scene.casual,
           "约会": Scene.casual, "商务": Scene.business, "正式": Scene.business}


def _action(text: str) -> AssistantAction:
    for word in ("试穿",):
        if word in text:
            return AssistantAction.tryon
    if any(word in text for word in ("规划", "行程", "出差", "旅行", "多日")):
        return AssistantAction.plan
    if any(word in text for word in ("推荐", "穿什么", "搭配")):
        return AssistantAction.recommend
    if any(word in text for word in ("衣橱", "衣柜", "入库", "录入", "单品")):
        return AssistantAction.wardrobe
    return AssistantAction.clarify


async def route_request(payload: AssistantRouteRequest) -> AssistantRouteResponse:
    """Use an OpenAI-compatible text model when configured, with a deterministic fallback."""
    text = payload.text
    context = payload.context
    arguments = context.model_dump(exclude_none=True, mode="json") if context else {}
    action = None
    api_key = os.getenv("XCLOSET_TEXT_API_KEY", "").strip()
    keyword_only = os.getenv("XCLOSET_ROUTE_KEYWORD_ONLY", "false").strip().lower() in {"1", "true", "yes"}
    if api_key and not keyword_only:
        base_url = os.getenv("XCLOSET_TEXT_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        model = os.getenv("XCLOSET_TEXT_MODEL", "gpt-4o-mini")
        prompt = (
            '判断意图并抽取字段，只返回 JSON：{"action":"wardrobe|recommend|tryon|plan|clarify",'
            '"arguments":{"city":"","date":"YYYY-MM-DD","scene":"commute|casual|business",'
            '"days":[{"date":"YYYY-MM-DD","scene":"commute"}],"max_items":1,"outfit_id":""}}。用户输入：' + text
        )
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={"model": model, "temperature": 0,
                          "messages": [{"role": "user", "content": prompt}],
                          "response_format": {"type": "json_object"}},
                )
                response.raise_for_status()
                raw = response.json()["choices"][0]["message"]["content"]
                parsed = json.loads(raw)
                action = AssistantAction(parsed.get("action"))
                model_args = parsed.get("arguments") or {}
                if isinstance(model_args, dict):
                    arguments.update({k: v for k, v in model_args.items() if v not in (None, "")})
        except Exception:
            action = None
    if action is None:
        action = _action(text)
    for city in _CITY_NAMES:
        if city in text and "city" not in arguments:
            arguments["city"] = city
            break
    if "date" not in arguments:
        match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
        if match:
            try:
                arguments["date"] = date.fromisoformat(match.group(1)).isoformat()
            except ValueError:
                pass
        else:
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            if "明天" in text:
                arguments["date"] = (today + timedelta(days=1)).isoformat()
            elif "今天" in text:
                arguments["date"] = today.isoformat()
    if "scene" not in arguments:
        for term, scene in _SCENES.items():
            if term in text:
                arguments["scene"] = scene.value
                break
    outfit_match = re.search(r"\b(outfit_[A-Za-z0-9_-]+)\b", text)
    if outfit_match and "outfit_id" not in arguments:
        arguments["outfit_id"] = outfit_match.group(1)

    if action is AssistantAction.plan and not arguments.get("days") and arguments.get("date"):
        arguments["days"] = [{"date": arguments["date"],
                              "scene": arguments.get("scene", Scene.commute.value)}]
    if action is AssistantAction.plan and "max_items" not in arguments:
        count = re.search(r"(?:不超过|最多|至多)\s*(\d+)\s*(?:件)?", text)
        if count:
            arguments["max_items"] = int(count.group(1))

    required = {AssistantAction.recommend: ("city", "date", "scene"),
                AssistantAction.plan: ("city", "days", "max_items"),
                AssistantAction.tryon: ("outfit_id",)}
    missing = [field for field in required.get(action, ()) if not arguments.get(field)]
    labels = {"city": "城市", "date": "日期", "scene": "场景", "days": "规划日期和每天的场景",
              "max_items": "打包衣物件数上限", "outfit_id": "要试穿的搭配"}
    if action is AssistantAction.clarify:
        question = "你想看衣橱、获取穿搭推荐、试穿，还是规划多日穿搭？"
        return AssistantRouteResponse(action=action, arguments={}, missing_fields=[], question=question)
    if missing:
        question = "请告诉我" + "、".join(labels[item] for item in missing) + "。"
        return AssistantRouteResponse(action=AssistantAction.clarify, arguments={},
                                      missing_fields=missing, question=question)
    arguments["text"] = text
    if payload.image_ids:
        arguments["image_ids"] = payload.image_ids
    return AssistantRouteResponse(action=action, arguments=arguments, missing_fields=[], question=None)
