"""天气工具（03）：字段、缓存 30 分钟、两组固定响应、失败分支。"""

from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import date
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.config import Settings
from app.core.errors import WeatherUnavailable
from app.guozijun.weather import FIXTURES, MemoryCache, WeatherService

DAY = date(2026, 11, 25)


def run(coro):
    return asyncio.run(coro)


def settings(**overrides) -> Settings:
    conf = {"weather_fixtures": "", "redis_url": ""}
    conf.update(overrides)
    return Settings(**conf)


class FixtureTests(unittest.TestCase):
    """04 的验收要「晴热」与「降温有雨」两组固定响应。"""

    def test_hot_fixture(self):
        service = WeatherService(settings(weather_fixtures="hot"))
        weather = run(service.get("上海", DAY))
        self.assertEqual(weather.apparent_temp_c, FIXTURES["hot"]["apparent_temp_c"])
        self.assertEqual(weather.rain_probability, 0)
        self.assertEqual(weather.city, "上海")
        self.assertEqual(weather.date, DAY)
        self.assertTrue(weather.fetched_at)

    def test_rain_fixture(self):
        service = WeatherService(settings(weather_fixtures="rain"))
        weather = run(service.get("上海", DAY))
        self.assertEqual(weather.rain_probability, 80)
        self.assertLess(weather.apparent_temp_c, 12)
        self.assertGreater(weather.wind_kph, 0)

    def test_fixture_is_deterministic(self):
        service = WeatherService(settings(weather_fixtures="hot"))
        first = run(service.get("上海", DAY))
        second = run(service.get("上海", DAY))
        self.assertEqual(first.apparent_temp_c, second.apparent_temp_c)
        self.assertEqual(first.rain_probability, second.rain_probability)

    def test_off_means_unavailable(self):
        service = WeatherService(settings(weather_fixtures="off"))
        with self.assertRaises(WeatherUnavailable):
            run(service.get("上海", DAY))

    def test_empty_city_is_unavailable(self):
        service = WeatherService(settings(weather_fixtures="hot"))
        with self.assertRaises(WeatherUnavailable):
            run(service.get("  ", DAY))


class LivePathTests(unittest.TestCase):
    """真实调用路径：用 MockTransport 假装 Open Meteo，验证字段映射与缓存命中。"""

    def _service(self, *, fail=False, unknown=False, daily=None) -> tuple[WeatherService, list[str]]:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            if fail:
                return httpx.Response(503, json={"error": "boom"})
            if "geocoding" in str(request.url):
                if unknown:
                    return httpx.Response(200, json={})
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"latitude": 31.23, "longitude": 121.47, "name": "上海"}
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "daily": {
                        "time": [DAY.isoformat()],
                        "apparent_temperature_max": [18.5],
                        "precipitation_probability_max": [30],
                        "wind_speed_10m_max": [12.0],
                        **(daily or {}),
                    }
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return WeatherService(settings(), client=client), calls

    def test_fields_mapped_from_open_meteo(self):
        service, _calls = self._service()

        async def scenario():
            return await service.get("上海", DAY)

        weather = run(scenario())
        self.assertAlmostEqual(weather.apparent_temp_c, 18.5)
        self.assertEqual(weather.rain_probability, 30)
        self.assertAlmostEqual(weather.wind_kph, 12.0)
        # 内部是 datetime，JSON 输出是 ISO 8601 字符串（02）
        self.assertIsNotNone(weather.fetched_at.tzinfo)
        self.assertIn("T", weather.model_dump(mode="json")["fetched_at"])

    def test_second_call_hits_cache(self):
        service, calls = self._service()

        async def scenario():
            await service.get("上海", DAY)
            await service.get("上海", DAY)  # 命中 30 分钟缓存
            return len(calls)

        # 第一次：geocoding + forecast = 2 次；第二次走缓存不再打外网
        self.assertEqual(run(scenario()), 2)

    def test_upstream_error_is_weather_unavailable(self):
        service, _calls = self._service(fail=True)

        async def scenario():
            return await service.get("上海", DAY)

        with self.assertRaises(WeatherUnavailable):
            run(scenario())

    def test_cache_ttl_is_30_minutes(self):
        self.assertEqual(settings().weather_cache_ttl, 30 * 60)

    def test_live_and_fixtures_never_share_snapshots(self):
        cache = MemoryCache()
        for mode in ('hot', 'rain'):
            service = WeatherService(settings(weather_fixtures=mode), cache=cache)
            self.assertEqual(run(service.get('上海', DAY)).apparent_temp_c, FIXTURES[mode]['apparent_temp_c'])
        live, calls = self._service()
        live.cache = cache
        self.assertEqual(run(live.get('上海', DAY)).apparent_temp_c, 18.5)
        self.assertEqual(len(calls), 2)

    def test_missing_city_never_substitutes_shanghai(self):
        service, calls = self._service(unknown=True)
        with self.assertRaisesRegex(WeatherUnavailable, '未找到'):
            run(service.get('未知城市', DAY))
        self.assertTrue(all('geocoding' in url for url in calls))

    def test_missing_or_mismatched_forecast_never_uses_defaults(self):
        for daily in ({'time': ['2026-11-26']}, {'apparent_temperature_max': [None]},
                      {'wind_speed_10m_max': []}, {'precipitation_probability_max': [101]}):
            with self.subTest(daily=daily), self.assertRaises(WeatherUnavailable):
                service, _ = self._service(daily=daily)
                run(service.get('上海', DAY))


class MultiDayTests(unittest.TestCase):
    def test_get_many_returns_each_day(self):
        service = WeatherService(settings(weather_fixtures="hot"))
        days = [date(2026, 11, 25), date(2026, 11, 26)]
        result = run(service.get_many("上海", days))
        self.assertEqual(set(result), set(days))
        for weather in result.values():
            self.assertEqual(weather.rain_probability, 0)

    def test_get_many_propagates_weather_error(self):
        service = WeatherService(settings(weather_fixtures="off"))
        with self.assertRaises(WeatherUnavailable):
            run(service.get_many("上海", [day for day in [DAY]]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
