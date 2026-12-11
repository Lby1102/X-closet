from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timezone

import httpx

from app.schemas import Weather


class WeatherUnavailable(RuntimeError):
    pass


class OpenMeteoWeather:
    """City/date weather tool with a 30-minute in-process cache."""

    def __init__(self, *, client_factory=httpx.AsyncClient):
        self.client_factory = client_factory
        self.cache: dict[tuple[str, date], tuple[float, Weather]] = {}
        self.lock = asyncio.Lock()

    async def get(self, city: str, day: date) -> Weather:
        key = (city.strip().casefold(), day)
        now = asyncio.get_running_loop().time()
        cached = self.cache.get(key)
        if cached and now - cached[0] < 1800:
            return cached[1]
        try:
            async with self.lock:
                cached = self.cache.get(key)
                if cached and now - cached[0] < 1800:
                    return cached[1]
                async with self.client_factory(timeout=15) as client:
                    geo = await client.get(
                        "https://geocoding-api.open-meteo.com/v1/search",
                        params={"name": city, "count": 1, "language": "zh", "format": "json"},
                    )
                    geo.raise_for_status()
                    results = geo.json().get("results") or []
                    if not results:
                        raise WeatherUnavailable(f"找不到城市：{city}")
                    place = results[0]
                    base = "https://api.open-meteo.com/v1/forecast"
                    params = {
                        "latitude": place["latitude"], "longitude": place["longitude"],
                        "start_date": day.isoformat(), "end_date": day.isoformat(),
                        "daily": "apparent_temperature_max,precipitation_probability_max,wind_speed_10m_max",
                        "timezone": "Asia/Shanghai",
                    }
                    response = await client.get(base, params=params)
                    response.raise_for_status()
                    data = response.json().get("daily", {})
                    if not data.get("time"):
                        raise WeatherUnavailable("天气服务没有返回请求日期的数据。")
                    weather = Weather(
                        apparent_temp_c=float(data["apparent_temperature_max"][0]),
                        rain_probability=int(data["precipitation_probability_max"][0] or 0),
                        wind_kph=float(data["wind_speed_10m_max"][0]),
                        fetched_at=datetime.now(timezone.utc),
                    )
                    self.cache[key] = (asyncio.get_running_loop().time(), weather)
                    return weather
        except WeatherUnavailable:
            raise
        except Exception as exc:
            raise WeatherUnavailable("天气服务暂时不可用。") from exc


class FixedWeather:
    """Deterministic cases used for acceptance and classroom demos."""

    def __init__(self, case: str):
        self.case = case.strip().lower()

    async def get(self, city: str, day: date) -> Weather:
        if self.case == "fail":
            raise WeatherUnavailable("固定输入模拟天气服务失败。")
        values = {
            "warm": (26, 0, 5),
            "hot": (32, 0, 4),
            "rain": (9, 85, 22),
        }
        if self.case not in values:
            raise WeatherUnavailable("XCLOSET_WEATHER_FIXTURES 只支持 warm、hot、rain、fail。")
        temp, rain, wind = values[self.case]
        return Weather(apparent_temp_c=temp, rain_probability=rain, wind_kph=wind,
                       fetched_at=datetime.now(timezone.utc))


def build_weather():
    fixture = os.getenv("XCLOSET_WEATHER_FIXTURES", "").strip()
    return FixedWeather(fixture) if fixture else OpenMeteoWeather()
