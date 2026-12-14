"""双语衣橱标签词表：颜色 / 风格 / 图案 / 版型 / 场景亲和。

问题背景
========
衣橱里同时存在中文与英文标签：种子数据写 ``white`` / ``minimal`` / ``commute``，
拍照识别与用户编辑写入 ``白色`` / ``简约`` / ``通勤``。此前推荐排序、禁忌过滤与
偏好记忆都只用 ``casefold()`` 后**精确比较**，于是「用户喜欢简约」匹配不到
``minimal`` 的上衣，「不要白色」也过滤不掉 ``white`` 的衬衫 —— 个性化推荐因此
不可信。

本模块把标签收敛到统一的**规范 ID**，并提供三档匹配分数：

* ``1.0`` 同义词（``白色`` ≡ ``white``）——不同写法，同一件事；
* ``0.5`` 同族/包含（``藏青`` ~ ``蓝色``；``oversized`` ~ ``oversized knit``）；
* ``0.0`` 无关。

设计约束
========
1. **不做破坏性改写**：只提供查询函数，存储层仍然保存用户原始标签与原始大小写，
   02 契约和既有数据库不受影响；
2. **未收录的词退回规范化字符串比较**，保证本模块上线前后行为不退化；
3. 场景亲和（:func:`scene_affinity`）只做**同分时的排序因子**，不会盖过用户
   显式偏好与反馈学到的权重 —— 见 ``app.tangruibin.adapters.RuleBasedStylist``。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "CATEGORY_DISPLAY",
    "COLOR_DISPLAY",
    "SCENE_LABELS",
    "canonical_id",
    "category_display",
    "color_display",
    "count_matches",
    "garment_surfaces",
    "match_score",
    "matches",
    "matches_any",
    "normalize_tag",
    "scene_affinity",
    "scene_label",
    "scene_of",
    "style_display",
    "tag_family",
    "weighted_preference_score",
]

# --------------------------------------------------------------------------- #
# 词表：规范 ID -> 同义词（中英混排，大小写不敏感）
# --------------------------------------------------------------------------- #
_COLOR_BUCKETS: dict[str, tuple[str, ...]] = {
    "black": ("black", "黑色", "黑", "纯黑", "炭黑", "墨黑", "jet black"),
    "white": ("white", "白色", "白", "纯白", "米白", "奶白", "象牙白", "ivory", "off white", "snow"),
    "gray": ("gray", "grey", "灰色", "灰", "浅灰", "深灰", "银灰", "charcoal"),
    "beige": ("beige", "米色", "驼色", "燕麦色", "杏色", "卡其", "卡其色", "khaki", "camel", "oatmeal"),
    "brown": ("brown", "棕色", "咖啡色", "深棕", "浅棕", "焦糖色", "栗色", "tan", "caramel"),
    "navy": ("navy", "藏青", "藏青色", "深蓝", "海军蓝", "navy blue", "midnight blue"),
    "blue": ("blue", "蓝色", "蓝", "宝蓝", "天蓝", "浅蓝", "雾霾蓝", "azure", "sky blue", "cobalt"),
    "denim": ("denim", "牛仔", "牛仔蓝", "水洗蓝", "indigo"),
    "olive": ("olive", "军绿", "橄榄绿", "墨绿", "dark green", "army green"),
    "green": ("green", "绿色", "绿", "薄荷绿", "草绿", "mint", "sage"),
    "red": ("red", "红色", "红", "酒红", "枣红", "砖红", "burgundy", "wine", "crimson"),
    "pink": ("pink", "粉色", "粉", "藕粉", "蜜桃粉", "blush", "rose"),
    "purple": ("purple", "紫色", "紫", "香芋紫", "violet", "lilac", "lavender"),
    "yellow": ("yellow", "黄色", "黄", "鹅黄", "柠檬黄", "mustard"),
    "orange": ("orange", "橙色", "橙", "橘色", "橘", "琥珀色", "apricot"),
}

_STYLE_BUCKETS: dict[str, tuple[str, ...]] = {
    # 注意："clean" 不并入 minimal：它常被当作独立标签使用（见
    # tests/test_rule_stylist_memory.py 的重复计分回归用例），并入会让两个不同
    # 标签被算成同一个概念、从而改变既有排序语义。
    "minimal": ("minimal", "minimalist", "简约", "极简", "简洁", "基础", "basic"),
    "commute": ("commute", "通勤", "上班", "职场", "office", "workday"),
    "business": ("business", "商务", "正装", "职业", "formal", "suit", "tailored"),
    "casual": ("casual", "休闲", "日常", "relaxed", "everyday"),
    "elegant": ("elegant", "优雅", "气质", "feminine", "chic"),
    "retro": ("retro", "复古", "vintage", "怀旧", "复古风"),
    "sporty": ("sporty", "运动", "athleisure", "健身", "sport"),
    "street": ("street", "街头", "streetwear", "潮流", "潮"),
    "neutral": ("neutral", "中性", "中性色", "无彩色"),
    "sweet": ("sweet", "甜美", "少女", "可爱", "girly"),
    "korean": ("korean", "韩系", "韩版", "k-style"),
    "japanese": ("japanese", "日系", "日式", "日韩", "muji"),
    "artsy": ("artsy", "文艺", "森系", "artistic"),
    "preppy": ("preppy", "学院", "学院风", "ivy"),
    "boho": ("boho", "波西米亚", "度假", "resort", "bohemian"),
    "layered": ("layered", "叠穿", "层次"),
}

_PATTERN_BUCKETS: dict[str, tuple[str, ...]] = {
    "solid": ("solid", "纯色", "素色", "单色", "plain"),
    "striped": ("striped", "stripe", "条纹", "竖条纹", "横条纹"),
    "plaid": ("plaid", "格子", "格纹", "checkered", "checked", "tartan"),
    "floral": ("floral", "碎花", "印花", "花卉", "flower"),
    "print": ("print", "图案", "graphic", "logo", "字母"),
    "polka": ("polka", "波点", "圆点", "dot"),
    "denim": ("denim", "牛仔"),
}

_FIT_BUCKETS: dict[str, tuple[str, ...]] = {
    "regular": ("regular", "常规", "标准", "合身", "适中"),
    "slim": ("slim", "修身", "紧身", "skinny", "fitted"),
    "loose": ("loose", "宽松", "oversized", "廓形", "超大", "relaxed"),
    "straight": ("straight", "直筒"),
    "wide": ("wide", "阔腿", "wide leg"),
    "cropped": ("cropped", "短款", "露脐"),
}

_KINDS: tuple[tuple[str, Mapping[str, tuple[str, ...]]], ...] = (
    ("color", _COLOR_BUCKETS),
    ("style", _STYLE_BUCKETS),
    ("pattern", _PATTERN_BUCKETS),
    ("fit", _FIT_BUCKETS),
)

#: 同族关系：``藏青`` 与 ``蓝色`` 不同桶，但同属蓝色系，匹配得 0.5 分。
_COLOR_FAMILY: dict[str, str] = {
    "navy": "blue",
    "denim": "blue",
    "olive": "green",
    "beige": "brown",
    "gray": "neutral",
}
_STYLE_FAMILY: dict[str, str] = {
    "commute": "workwear",
    "business": "workwear",
    "minimal": "classic",
    "elegant": "classic",
    "neutral": "classic",
    "preppy": "classic",
    "retro": "expressive",
    "street": "expressive",
    "artsy": "expressive",
    "boho": "expressive",
    "sweet": "expressive",
    "sporty": "athletic",
    "casual": "relaxed",
}

_FAMILIES: dict[str, dict[str, str]] = {
    "color": _COLOR_FAMILY,
    "style": _STYLE_FAMILY,
    "pattern": {},
    "fit": {},
}

#: 展示用中文名（理由文案用中文，不随标签语言变化）。
COLOR_DISPLAY: dict[str, str] = {
    "black": "黑色", "white": "白色", "gray": "灰色", "beige": "米色",
    "brown": "棕色", "navy": "藏青", "blue": "蓝色", "denim": "牛仔蓝",
    "olive": "军绿", "green": "绿色", "red": "红色", "pink": "粉色",
    "purple": "紫色", "yellow": "黄色", "orange": "橙色",
}

_STYLE_DISPLAY: dict[str, str] = {
    "minimal": "简约", "commute": "通勤", "business": "商务", "casual": "休闲",
    "elegant": "优雅", "retro": "复古", "sporty": "运动", "street": "街头",
    "neutral": "中性", "sweet": "甜美", "korean": "韩系", "japanese": "日系",
    "artsy": "文艺", "preppy": "学院", "boho": "度假", "layered": "叠穿",
}

CATEGORY_DISPLAY: dict[str, str] = {
    "top": "上衣", "bottom": "下装", "dress": "连衣裙",
    "shoes": "鞋履", "outerwear": "外套",
}

SCENE_LABELS: dict[str, str] = {
    "commute": "通勤", "casual": "休闲", "business": "商务",
}

#: 场景 -> {规范风格 ID: 权重}。正数加分、负数减分；只在显式偏好与反馈权重
#: 打平时生效，用于让同一衣橱在不同场景下给出不同组合与不同理由。
_SCENE_STYLE_WEIGHTS: dict[str, dict[str, float]] = {
    "commute": {
        "commute": 1.0, "minimal": 0.8, "neutral": 0.6, "elegant": 0.6,
        "business": 0.5, "preppy": 0.3, "layered": 0.3,
        "sporty": -0.5, "street": -0.3,
    },
    "business": {
        "business": 1.0, "formal": 1.0, "elegant": 0.8, "minimal": 0.6,
        "neutral": 0.6, "commute": 0.5,
        "sporty": -0.8, "street": -0.7, "casual": -0.5, "sweet": -0.4,
    },
    "casual": {
        "casual": 1.0, "sporty": 0.8, "street": 0.6, "retro": 0.5,
        "japanese": 0.4, "korean": 0.4, "sweet": 0.4, "minimal": 0.3,
        "business": -0.7, "formal": -0.7,
    },
}

_WHITESPACE = re.compile(r"\s+")
_SEPARATORS = re.compile(r"[_\-\u00b7/]+")


def normalize_tag(value: Any) -> str:
    """规范化一个标签：去空白、转小写、折叠分隔符（``off-white`` == ``off white``）。"""
    if value is None:
        return ""
    text = str(getattr(value, "value", value)).strip().casefold()
    if not text:
        return ""
    text = _SEPARATORS.sub(" ", text)
    return _WHITESPACE.sub(" ", text).strip()


def _compact(text: str) -> str:
    """去掉一切空白，用于跨写法比较（``off white`` -> ``offwhite``）。"""
    return _WHITESPACE.sub("", text)


#: 规范化写法 -> (kind, 规范 ID)。模块导入时构建一次。
_INDEX: dict[str, tuple[str, str]] = {}
for _kind, _buckets in _KINDS:
    for _canonical, _aliases in _buckets.items():
        for _alias in _aliases:
            _normalized = normalize_tag(_alias)
            if _normalized:
                _INDEX.setdefault(_normalized, (_kind, _canonical))
                _INDEX.setdefault(_compact(_normalized), (_kind, _canonical))
        _INDEX.setdefault(normalize_tag(_canonical), (_kind, _canonical))
        _INDEX.setdefault(_compact(_canonical), (_kind, _canonical))
del _kind, _buckets, _canonical, _aliases, _alias, _normalized


def _resolve(value: Any) -> tuple[str, str] | None:
    """返回 ``(kind, 规范 ID)``；未收录返回 ``None``。"""
    text = normalize_tag(value)
    if not text:
        return None
    found = _INDEX.get(text) or _INDEX.get(_compact(text))
    return found


def canonical_id(value: Any) -> str | None:
    """规范 ID（``白色``/``white`` -> ``white``）；未收录返回 ``None``。"""
    found = _resolve(value)
    return found[1] if found else None


def tag_family(value: Any) -> str | None:
    """同族名（``藏青`` -> ``blue``，``business`` -> ``workwear``）。

    没有显式分组的规范 ID 自成一组，因此 ``蓝色`` 的族名就是 ``blue``，
    与 ``藏青``（族名 ``blue``）同族。
    """
    found = _resolve(value)
    if not found:
        return None
    kind, canonical = found
    return _FAMILIES.get(kind, {}).get(canonical, canonical)


def match_score(left: Any, right: Any) -> float:
    """两个标签的匹配分数：1.0 同义、0.5 同族或包含、0.0 无关。"""
    raw_left, raw_right = normalize_tag(left), normalize_tag(right)
    if not raw_left or not raw_right:
        return 0.0
    if raw_left == raw_right or _compact(raw_left) == _compact(raw_right):
        return 1.0

    resolved_left, resolved_right = _resolve(raw_left), _resolve(raw_right)
    if resolved_left and resolved_right:
        if resolved_left[0] != resolved_right[0]:
            # 颜色与风格同名不同义（例如 ``denim`` 既是颜色也是图案）：
            # 只有落在同一个 kind 上才算匹配。
            return 0.0
        if resolved_left[1] == resolved_right[1]:
            return 1.0
        families = _FAMILIES.get(resolved_left[0], {})
        group_left = families.get(resolved_left[1], resolved_left[1])
        group_right = families.get(resolved_right[1], resolved_right[1])
        if group_left == group_right:
            return 0.5
        return 0.0

    # 未收录的词：保留既有「包含即命中」的行为，但要求两边长度 ≥ 2，避免单字误伤。
    compact_left, compact_right = _compact(raw_left), _compact(raw_right)
    if min(len(compact_left), len(compact_right)) >= 2 and (
        compact_left in compact_right or compact_right in compact_left
    ):
        return 0.5
    return 0.0


def matches(left: Any, right: Any) -> bool:
    return match_score(left, right) > 0.0


def matches_any(values: Iterable[Any], candidates: Iterable[Any]) -> bool:
    """``values`` 中任意一个与 ``candidates`` 中任意一个匹配即返回 True。"""
    pool = [normalize_tag(item) for item in candidates if normalize_tag(item)]
    if not pool:
        return False
    for value in values:
        if not normalize_tag(value):
            continue
        for candidate in pool:
            if match_score(value, candidate) > 0.0:
                return True
    return False


def count_matches(values: Iterable[Any], candidates: Iterable[Any]) -> float:
    """按匹配分数累加（每个 ``candidates`` 项最多贡献一次最高分）。"""
    pool = [normalize_tag(item) for item in candidates if normalize_tag(item)]
    if not pool:
        return 0.0
    total = 0.0
    for value in values:
        best = 0.0
        for candidate in pool:
            best = max(best, match_score(value, candidate))
        total += best
    return total


def garment_surfaces(tags: Any) -> list[str]:
    """把单品的可比较标签摊平成一个列表（风格标签 + 颜色 + 图案 + 版型）。"""
    surfaces: list[str] = []
    if tags is None:
        return surfaces
    for style in getattr(tags, "style_tags", None) or []:
        text = normalize_tag(style)
        if text:
            surfaces.append(text)
    for attribute in ("color", "pattern", "fit"):
        text = normalize_tag(getattr(tags, attribute, None))
        if text:
            surfaces.append(text)
    return surfaces


def weighted_preference_score(
    weights: Mapping[str, float] | None, surfaces: Sequence[str]
) -> float:
    """把记忆里学到的标签权重按同义/同族折算到一件衣物上。

    ``weights`` 的键是记忆模块保存的小写标签；衣物标签可能是另一种语言。
    每个权重键只计一次（取与衣物标签的最高匹配分），因此一件衣物不会因为
    「颜色、风格、图案都是同一个词」而被重复计分。
    """
    if not weights:
        return 0.0
    total = 0.0
    for key, weight in weights.items():
        try:
            value = float(weight)
        except (TypeError, ValueError):
            continue
        if not value:
            continue
        best = 0.0
        for surface in surfaces:
            best = max(best, match_score(key, surface))
            if best >= 1.0:
                break
        if best:
            total += value * best
    return total


def scene_of(*candidates: Any) -> str | None:
    """从若干候选值里解析出场景值（``Scene`` 枚举 / 字符串 / 带 ``scene`` 的对象）。"""
    for candidate in candidates:
        if candidate is None:
            continue
        value = getattr(candidate, "scene", candidate)
        text = normalize_tag(value)
        if text in _SCENE_STYLE_WEIGHTS:
            return text
    return None


def scene_affinity(surfaces: Sequence[str], scene: str | None) -> float:
    """场景亲和分：正数偏好、负数回避；``scene`` 未知时恒为 0。

    同一个概念只计一次（``style_tags=["minimal","简约"]`` 视为一个 minimal），
    否则中英文混排的衣物会因为「同一个意思写了两遍」而被重复加分。
    """
    if not scene:
        return 0.0
    weights = _SCENE_STYLE_WEIGHTS.get(normalize_tag(scene))
    if not weights:
        return 0.0
    canonical_ids = {canonical_id(surface) for surface in surfaces}
    return sum(weights.get(item, 0.0) for item in canonical_ids if item)


def scene_label(scene: Any) -> str:
    return SCENE_LABELS.get(normalize_tag(scene), normalize_tag(scene) or "当前")


def color_display(value: Any) -> str:
    canonical = canonical_id(value)
    if canonical and canonical in COLOR_DISPLAY:
        return COLOR_DISPLAY[canonical]
    text = str(getattr(value, "value", value) or "").strip()
    return text or "素色"


def style_display(value: Any) -> str:
    canonical = canonical_id(value)
    if canonical and canonical in _STYLE_DISPLAY:
        return _STYLE_DISPLAY[canonical]
    return str(value).strip()


def category_display(value: Any) -> str:
    text = normalize_tag(value)
    return CATEGORY_DISPLAY.get(text, text or "单品")
