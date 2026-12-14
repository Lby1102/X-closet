"""中文自然语言参数抽取（意图路由的规则兜底）。

为什么需要它
============
02 的 ``POST /assistant/route`` 要「先判断意图，再抽取参数，缺必填项才补问」。
原实现的规则回退只做关键词分类，**不抽任何参数**；一旦没有配置文本模型密钥
（本机离线演示、单测、评审环境都是这种情况），用户即使说清了「明天上海通勤
穿什么」也会被反复追问城市、日期、场景。

本模块把这句话里已经给出的信息用规则抽出来：

* 城市：常见城市名表 + ``在/去/到/从`` 引导 + ``X市`` 后缀；
* 日期：今天/明天/后天/大后天、N 天后、下周X/周X、``2026-12-15``/``12月15日``；
* 场景：通勤/商务/休闲 三类的常见说法；
* 行李上限：``最多 5 件`` 这类表达。

抽取结果只作为**兜底**使用：模型给出的参数优先，前端显式 ``context`` 优先级最高。
"""

from __future__ import annotations

import re
from datetime import date as DateType
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

__all__ = [
    "DEFAULT_TIMEZONE",
    "extract_arguments",
    "extract_city",
    "extract_date",
    "extract_duration_days",
    "extract_max_items",
    "extract_scene",
    "known_cities",
]

DEFAULT_TIMEZONE = "Asia/Shanghai"

#: 常见城市（含直辖市、省会与主要城市）。按名称长度降序匹配，避免「上海」被「海」截断。
_CITIES: tuple[str, ...] = (
    "北京", "上海", "天津", "重庆", "广州", "深圳", "杭州", "南京", "苏州", "成都",
    "武汉", "西安", "长沙", "郑州", "青岛", "宁波", "厦门", "福州", "合肥", "济南",
    "大连", "沈阳", "哈尔滨", "长春", "石家庄", "太原", "南昌", "南宁", "昆明", "贵阳",
    "兰州", "银川", "西宁", "乌鲁木齐", "呼和浩特", "拉萨", "海口", "三亚", "珠海",
    "佛山", "东莞", "中山", "惠州", "无锡", "常州", "南通", "温州", "嘉兴", "绍兴",
    "台州", "金华", "徐州", "扬州", "烟台", "潍坊", "洛阳", "唐山", "保定", "包头",
    "香港", "澳门", "台北", "高雄", "新加坡", "东京", "首尔", "纽约", "伦敦", "巴黎",
    "悉尼", "墨尔本", "旧金山", "洛杉矶", "温哥华", "多伦多", "柏林", "米兰",
)

_CITY_SUFFIX = re.compile(r"([\u4e00-\u9fff]{2,8}?)市")
#: ``去 X 出差`` 这类句式：只有后面紧跟出行语境才认为是城市，避免把
#: 「在公司上班」「在学校开会」里的地点名词误判成城市。
_CITY_AFTER_VERB = re.compile(
    r"(?:在|去|到|来)\s*([\u4e00-\u9fff]{2,6}?)(?:市)?"
    r"(?:出差|旅行|旅游|玩|上班|开会|办事|住|待)"
)
_CITY_ROUTE = re.compile(r"从\s*([\u4e00-\u9fff]{2,6}?)\s*(?:到|去|飞|回)\s*([\u4e00-\u9fff]{2,6}?)(?:市|\s|$)")

#: 不是城市的常见地点词：命中即放弃 ``去 X …`` 这条启发式。
_NOT_CITY = frozenset({
    "家", "家里", "公司", "学校", "单位", "宿舍", "办公室", "教室", "楼下", "楼上",
    "附近", "外面", "哪儿", "哪里", "这里", "那里", "公园", "商场", "医院", "机场",
    "车站", "地铁", "餐厅", "咖啡", "健身房", "海边", "山上",
})

#: 场景关键词。顺序即优先级：先命中更具体的说法。
_SCENE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("business", (
        "商务", "面试", "见客户", "客户会", "开会", "会议", "汇报", "谈判", "签约",
        "正式", "正装", "路演", "年会", "上台", "演讲", "重要场合", "出差", "business",
    )),
    ("commute", (
        "通勤", "上班", "办公", "工作日", "公司", "打卡", "通勤路上", "commute",
    )),
    ("casual", (
        "休闲", "逛街", "约会", "聚会", "周末", "日常", "出游", "看展", "咖啡",
        "朋友", "轻松", "随便穿", "casual", "度假", "旅行", "旅游",
    )),
)

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_NUMERIC_DATE = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?")
_COMPACT_DATE = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
_MONTH_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
_SLASH_MONTH_DAY = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)")
_DAYS_LATER = re.compile(r"([0-9]+|[一二两三四五六七八九十])\s*天(?:以)?后")

#: 行程时长：「三天」「两日游」「一周」。``(?!\s*[以后])`` 排除「三天后」这类时点表达。
_DURATION = re.compile(
    r"([0-9]+|[一二两三四五六七八九十])\s*(天|日|周|星期|礼拜)(?!\s*[以后])"
)
_DURATION_UNIT_DAYS = {"天": 1, "日": 1, "周": 7, "星期": 7, "礼拜": 7}

_MAX_ITEMS = re.compile(
    r"(?:最多|不超过|上限|只带|控制在|限制在)\s*(?:带|装|放|拿|收)?\s*"
    r"([0-9]+|[一二两三四五六七八九十])\s*(?:件|套)"
)


def known_cities() -> tuple[str, ...]:
    """已知城市表（测试与前端提示可复用）。"""
    return _CITIES


def _to_int(text: str) -> int | None:
    text = str(text).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if len(text) == 2 and text[0] == "十" and text[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[text[1]]
    if len(text) == 2 and text[1] == "十" and text[0] in _CN_DIGITS:
        return _CN_DIGITS[text[0]] * 10
    return None


def extract_city(text: str) -> str | None:
    """从一句话里抽城市；同句出现多个时取最后一个（目的地优先）。"""
    if not text:
        return None
    for match in _CITY_ROUTE.finditer(text):
        destination = match.group(2).strip()
        if destination:
            return destination

    candidates: list[tuple[int, str]] = []
    # 长名优先，避免「上海」里的「海」被当成别的城市
    for city in sorted(_CITIES, key=len, reverse=True):
        index = text.rfind(city)
        if index >= 0:
            candidates.append((index, city))
    if candidates:
        return max(candidates, key=lambda item: item[0])[1]

    match = _CITY_SUFFIX.search(text)
    if match:
        return match.group(1).strip()
    match = _CITY_AFTER_VERB.search(text)
    if match:
        city = match.group(1).strip()
        if city and city not in _NOT_CITY:
            return city
    return None


def _today(now: datetime | None) -> DateType:
    active = now or datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
    return active.date()


def _weekday_date(today: DateType, target: int, *, next_week: bool) -> DateType:
    """``target``：周一=0。``next_week`` 表示「下周X」。"""
    monday = today - timedelta(days=today.weekday())
    if next_week:
        return monday + timedelta(days=7 + target)
    candidate = monday + timedelta(days=target)
    if candidate < today:
        candidate += timedelta(days=7)
    return candidate


_WEEKDAY_NAMES = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
    "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6,
}
_WEEKDAY = re.compile(r"(下|本|这|上)?\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])")


def extract_date(text: str, *, now: datetime | None = None) -> str | None:
    """抽取日期，返回 ``YYYY-MM-DD``；抽不到返回 ``None``。"""
    if not text:
        return None
    today = _today(now)

    match = _NUMERIC_DATE.search(text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return DateType(year, month, day).isoformat()
        except ValueError:
            return None
    match = _COMPACT_DATE.search(text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return DateType(year, month, day).isoformat()
        except ValueError:
            return None
    match = _MONTH_DAY.search(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        try:
            return DateType(today.year, month, day).isoformat()
        except ValueError:
            return None
    match = _SLASH_MONTH_DAY.search(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                return DateType(today.year, month, day).isoformat()
            except ValueError:
                return None

    # 相对日期：长词优先，避免「大后天」被「后天」截断
    relative = (
        ("大后天", 3), ("后天", 2), ("明天", 1), ("明日", 1), ("明早", 1),
        ("今天", 0), ("今日", 0), ("今晚", 0), ("本日", 0),
    )
    for word, offset in relative:
        if word in text:
            return (today + timedelta(days=offset)).isoformat()

    match = _DAYS_LATER.search(text)
    if match:
        days = _to_int(match.group(1))
        if days is not None:
            return (today + timedelta(days=days)).isoformat()

    match = _WEEKDAY.search(text)
    if match:
        prefix, name = match.group(1), match.group(2)
        target = _WEEKDAY_NAMES[name]
        if prefix == "下":
            return _weekday_date(today, target, next_week=True).isoformat()
        return _weekday_date(today, target, next_week=False).isoformat()

    if "周末" in text:
        return _weekday_date(today, 5, next_week="下周末" in text or "下个周末" in text).isoformat()
    return None


def extract_scene(text: str) -> str | None:
    """抽取场景：``commute`` / ``business`` / ``casual``。"""
    if not text:
        return None
    lowered = text.casefold()
    for scene, keywords in _SCENE_KEYWORDS:
        for keyword in keywords:
            if keyword in lowered:
                return scene
    return None


def extract_max_items(text: str) -> int | None:
    """抽取行李件数上限（``最多 5 件`` / ``最多带5件`` → 5）。"""
    if not text:
        return None
    match = _MAX_ITEMS.search(text)
    if not match:
        return None
    value = _to_int(match.group(1))
    if value is None or value < 1:
        return None
    return value


def extract_duration_days(text: str) -> int | None:
    """抽取行程时长（天）。``三天`` → 3、``一周`` → 7；``三天后`` 属于日期不算时长。"""
    if not text:
        return None
    match = _DURATION.search(text)
    if not match:
        return None
    value = _to_int(match.group(1))
    if value is None or value < 1:
        return None
    days = value * _DURATION_UNIT_DAYS.get(match.group(2), 1)
    return days if 1 <= days <= 7 else None


def extract_arguments(
    text: str, *, now: datetime | None = None
) -> dict[str, Any]:
    """一次性抽取所有可识别参数；抽不到的字段不会出现在结果里。"""
    arguments: dict[str, Any] = {}
    city = extract_city(text)
    if city:
        arguments["city"] = city
    day = extract_date(text, now=now)
    if day:
        arguments["date"] = day
    scene = extract_scene(text)
    if scene:
        arguments["scene"] = scene
    max_items = extract_max_items(text)
    if max_items is not None:
        arguments["max_items"] = max_items
    duration = extract_duration_days(text)
    if duration is not None:
        arguments["duration_days"] = duration
    return arguments
