"""天气工具（03 · ``weather.get(city, date)``）。

03 的要求：
    * 输入 ``city`` / ``date``；输出 ``apparent_temp_c``（体感温度，℃）、
      ``rain_probability``（降雨概率，0–100 的整数）、``wind_kph``（风速 km/h）、
      ``fetched_at``（ISO 8601）；
    * 按城市和日期先查缓存，未命中再调 **Open Meteo**，**缓存 30 分钟**；
    * 天气失败按天气错误终止本任务（``WEATHER_UNAVAILABLE``）。

04 的验收要求准备「晴热」与「降温有雨」两组**固定响应**，用
``XCLOSET_WEATHER_FIXTURES=hot|rain`` 切换，演示与测试都不依赖外网。
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import date as DateType
from typing import Any, Protocol

import httpx

from app.core.config import Settings
from app.core.errors import WeatherUnavailable
from app.core.time import now_utc_naive, to_iso
from app.shared.models import Weather

__all__ = [
    "FIXTURES",
    "MemoryCache",
    "RedisCache",
    "WeatherCache",
    "WeatherService",
    "build_cache",
]

logger = logging.getLogger(__name__)

#: 04 的两组固定响应（晴热 / 降温有雨）
FIXTURES: dict[str, dict[str, Any]] = {
    "hot": {
        "apparent_temp_c": 36.0,
        "rain_probability": 0,
        "wind_kph": 8.0,
        "note": "晴热：高温少雨",
    },
    "rain": {
        "apparent_temp_c": 9.5,
        "rain_probability": 80,
        "wind_kph": 22.0,
        "note": "降温有雨",
    },
}


# --------------------------------------------------------------------------- #
# 缓存
# --------------------------------------------------------------------------- #
class WeatherCache(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, ttl: int) -> None: ...


class MemoryCache:
    """进程内 TTL 缓存（无 Redis 时的默认实现）。"""

    def __init__(self) -> None:
        self._data: dict[str, tuple[float, str]] = {}

    def get(self, key: str) -> str | None:
        import time

        item = self._data.get(key)
        if item is None:
            return None
        expire_at, value = item
        if expire_at < time.monotonic():
            self._data.pop(key, None)
            return None
        return value

    def set(self, key: str, value: str, ttl: int) -> None:
        import time

        self._data[key] = (time.monotonic() + max(1, ttl), value)


class RedisCache:
    """Redis 缓存（03：Redis 按城市和日期缓存 30 分钟）。

    Redis 不可用时**自动降级**为进程内缓存，并只警告一次 —— 天气是推荐的硬前置，
    不能因为缓存不可用就把整条推荐链打断。
    """

    def __init__(self, url: str, *, ttl: int = 1800) -> None:
        import redis  # 延迟导入：未装 redis 也能用内存缓存

        self._client = redis.Redis.from_url(url, decode_responses=True)
        self._fallback = MemoryCache()
        self._warned = False
        self.ttl = ttl

    def get(self, key: str) -> str | None:
        try:
            return self._client.get(key)
        except Exception as exc:  # pragma: no cover - 依赖真实 Redis
            self._warn(exc)
            return self._fallback.get(key)

    def set(self, key: str, value: str, ttl: int) -> None:
        try:
            self._client.setex(key, ttl, value)
        except Exception as exc:  # pragma: no cover
            self._warn(exc)
            self._fallback.set(key, value, ttl)

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            logger.warning("Redis 不可用，天气缓存降级为进程内：%s", exc)
            self._warned = True


def build_cache(settings: Settings) -> WeatherCache:
    if settings.redis_url:
        try:
            return RedisCache(settings.redis_url, ttl=settings.weather_cache_ttl)
        except Exception as exc:  # pragma: no cover - 未装 redis 客户端
            logger.warning("Redis 初始化失败，改用进程内缓存：%s", exc)
    return MemoryCache()


# --------------------------------------------------------------------------- #
# 天气服务
# --------------------------------------------------------------------------- #
@dataclass
class _Geo:
    latitude: float
    longitude: float
    name: str


class WeatherService:
    """``weather.get(city, date)`` 的实现。"""

    def __init__(
        self,
        settings: Settings,
        *,
        cache: WeatherCache | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache if cache is not None else build_cache(settings)
        self._client = client
        self.fixtures = settings.weather_fixtures
        self.ttl = int(settings.weather_cache_ttl)

    # ---- 对外 ------------------------------------------------------------ #
    async def get(self, city: str, date: DateType | str) -> Weather:
        """取某城市某天的天气；失败抛 ``WeatherUnavailable``。"""
        name = str(city or "").strip()
        if not name:
            raise WeatherUnavailable("缺少城市，无法查询天气")
        day = date if isinstance(date, DateType) else DateType.fromisoformat(str(date))

        if self.fixtures == "off":
            raise WeatherUnavailable("天气服务不可用（XCLOSET_WEATHER_FIXTURES=off）")

        cache_key = f"weather:{self.fixtures or 'live'}:{name}:{day.isoformat()}"
        cached = self.cache.get(cache_key)
        if cached:
            try:
                return Weather(**json.loads(cached))
            except Exception:  # pragma: no cover - 缓存脏数据
                logger.warning("天气缓存解析失败，重新查询 %s", cache_key)

        if self.fixtures in FIXTURES:
            weather = self._from_fixture(name, day)
        else:
            weather = await self._fetch(name, day)

        try:
            self.cache.set(cache_key, weather.model_dump_json(), self.ttl)
        except Exception:  # pragma: no cover - 缓存写失败不影响主流程
            logger.warning("天气缓存写入失败 city=%s date=%s", name, day)
        return weather

    async def get_many(
        self, city: str, dates: list[DateType]
    ) -> dict[DateType, Weather]:
        """并行查多天（03：多日规划逐日天气并行查询）。"""
        import asyncio

        results = await asyncio.gather(
            *(self.get(city, day) for day in dates), return_exceptions=True
        )
        weather: dict[DateType, Weather] = {}
        for day, item in zip(dates, results):
            if isinstance(item, BaseException):
                if isinstance(item, WeatherUnavailable):
                    raise item
                raise WeatherUnavailable(f"{day} 天气查询失败：{item}") from item
            weather[day] = item
        return weather

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---- 内部 ------------------------------------------------------------ #
    def _from_fixture(self, city: str, day: DateType) -> Weather:
        fixture = FIXTURES[self.fixtures]
        return Weather(
            apparent_temp_c=float(fixture["apparent_temp_c"]),
            rain_probability=int(fixture["rain_probability"]),
            wind_kph=float(fixture["wind_kph"]),
            fetched_at=to_iso(),
            city=city,
            date=day,
        )

    async def _fetch(self, city: str, day: DateType) -> Weather:
        client = self._client or httpx.AsyncClient(timeout=self.settings.weather_timeout)
        owns_client = self._client is None
        try:
            geo = await self._geocode(client, city)
            params = {
                "latitude": geo.latitude,
                "longitude": geo.longitude,
                "daily": "apparent_temperature_max,precipitation_probability_max,"
                "wind_speed_10m_max",
                "timezone": "Asia/Shanghai",
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
            }
            response = await client.get(self.settings.forecast_url, params=params)
            if response.status_code == 400:
                raise WeatherUnavailable("无法查询该日期的预报，请选择近期日期。")
            response.raise_for_status()
            daily = response.json()["daily"]
            if not isinstance(daily, dict) or daily.get("time") != [day.isoformat()]:
                raise WeatherUnavailable("预报日期不匹配，请调整日期或稍后重试。")
            rain = _daily_value(daily, "precipitation_probability_max")
            wind = _daily_value(daily, "wind_speed_10m_max")
            if not 0 <= rain <= 100 or wind < 0:
                raise WeatherUnavailable("天气数据异常，请稍后重试。")
            return Weather(
                apparent_temp_c=_daily_value(daily, "apparent_temperature_max"),
                rain_probability=round(rain),
                wind_kph=wind,
                fetched_at=to_iso(),
                city=city,
                date=day,
            )
        except WeatherUnavailable:
            raise
        except httpx.HTTPError as exc:
            raise WeatherUnavailable("天气服务暂时不可用，请稍后重试。") from exc
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise WeatherUnavailable("天气数据无法解析，请稍后重试。") from exc
        finally:
            if owns_client:
                await client.aclose()

    async def _geocode(self, client: httpx.AsyncClient, city: str) -> _Geo:
        key = f"geo:{city}"
        cached = self.cache.get(key)
        if cached:
            try:
                payload = json.loads(cached)
                return _Geo(
                    latitude=float(payload["latitude"]),
                    longitude=float(payload["longitude"]),
                    name=str(payload.get("name", city)),
                )
            except Exception:  # pragma: no cover
                pass

        # 中文城市名先按 zh 搜一次，没有再按默认语言搜
        for extra in ({"language": "zh"}, {}):
            params = {"name": city, "count": 1, "format": "json", **extra}
            try:
                response = await client.get(self.settings.geocode_url, params=params)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise WeatherUnavailable("城市定位服务暂时不可用，请稍后重试。") from exc
            results = (response.json() or {}).get("results") or []
            if results:
                item = results[0]
                geo = _Geo(
                    latitude=float(item["latitude"]),
                    longitude=float(item["longitude"]),
                    name=str(item.get("name", city)),
                )
                try:
                    self.cache.set(key, json.dumps(geo.__dict__, ensure_ascii=False), 7 * 24 * 3600)
                except Exception:  # pragma: no cover
                    pass
                return geo

        raise WeatherUnavailable("未找到该城市，请核对城市名称。")


# --------------------------------------------------------------------------- #
# 解析助手
# --------------------------------------------------------------------------- #
def _daily_value(daily: dict[str, Any], field: str) -> float:
    values = daily.get(field)
    if not isinstance(values, list) or len(values) != 1 or type(values[0]) not in (int, float):
        raise WeatherUnavailable("当天预报不完整，请选择其他日期或稍后重试。")
    if not math.isfinite(values[0]):
        raise WeatherUnavailable("天气数据异常，请稍后重试。")
    return float(values[0])
