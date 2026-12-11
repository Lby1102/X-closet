"""时间工具：存储统一 UTC，展示按 Asia/Shanghai（02 约定）。"""

from __future__ import annotations

from datetime import date as DateType
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

__all__ = [
    "SHANGHAI",
    "now_utc",
    "now_utc_naive",
    "parse_date",
    "to_iso",
    "today_shanghai",
]

SHANGHAI = ZoneInfo("Asia/Shanghai")


def now_utc() -> datetime:
    """当前时间（带时区）。对外展示、日志用。"""
    return datetime.now(timezone.utc)


def now_utc_naive() -> datetime:
    """当前时间（不带时区，值仍是 UTC）。

    库里统一存这个形态：SQLite 不保存时区，若混用 aware/naive 会在比较（例如
    running 超时扫描）时直接抛 TypeError。
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_iso(value: datetime | None = None) -> str:
    """ISO 8601（带时区偏移），用于 ``fetched_at`` 这类对外字段。"""
    moment = value or now_utc()
    if moment.tzinfo is None:  # pragma: no cover - 兜底
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.isoformat()


def today_shanghai() -> DateType:
    """按上海时区取"今天"，避免跨零点时算错一天。"""
    return now_utc().astimezone(SHANGHAI).date()


def parse_date(value: str | DateType) -> DateType:
    """解析 YYYY-MM-DD（02 规定的日期格式）。"""
    if isinstance(value, DateType):
        return value
    return DateType.fromisoformat(str(value).strip())
