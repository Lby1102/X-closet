"""运行配置。

全部可用环境变量覆盖，前缀 ``XCLOSET_``。默认值面向「本机一条命令就能跑」：
SQLite + 本地磁盘 + 进程内 Worker；接 PostgreSQL / Redis / Celery 只改环境变量。

    XCLOSET_DATABASE_URL=postgresql+psycopg2://user:pass@localhost:5432/xcloset
    XCLOSET_JOB_BACKEND=celery
    XCLOSET_REDIS_URL=redis://localhost:6379/0
    XCLOSET_WEATHER_FIXTURES=hot        # 04 验收：晴热
    XCLOSET_WEATHER_FIXTURES=rain       # 04 验收：降温有雨
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["Settings", "get_settings"]


def _default_runtime_dir() -> Path:
    """``backend/runtime``：SQLite 与临时文件都放这里（已被 .gitignore 排除）。"""
    return Path(__file__).resolve().parents[2] / "runtime"


class Settings(BaseSettings):
    """一份配置对象，可在测试里直接构造覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="XCLOSET_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "X Closet API"
    version: str = "1.0.0"
    debug: bool = False
    api_prefix: str = "/api/v1"

    # ---- 数据库 ---------------------------------------------------------- #
    # 开发默认 SQLite；生产按 03 用 PostgreSQL。
    database_url: str = ""
    sql_echo: bool = False

    # ---- 图片上传 -------------------------------------------------------- #
    media_root: str = ""
    media_url_prefix: str = "/media"
    max_image_bytes: int = 10 * 1024 * 1024  # 02：单张上限 10 MB

    # ---- 鉴权 ------------------------------------------------------------ #
    # 02：课程演示用 X-User-Id 指定预置用户，缺失或未知返回 401。
    # 逗号分隔；留空表示不校验白名单（仅本地开发）。
    preset_users: str = "u_1,u_demo"

    # ---- 任务框架 -------------------------------------------------------- #
    # inline  ：提交后在本进程立即执行（最快，适合单测）
    # polling ：写库后由独立 Worker 轮询认领（无 Redis 也能演示 queued->running）
    # celery  ：Celery + Redis（03 的目标形态）
    job_backend: str = "polling"
    job_timeout_seconds: float = 300.0  # 03：执行超时 300 秒
    job_poll_interval: float = 0.2
    job_max_attempts: int = 2

    celery_broker_url: str = "redis://127.0.0.1:6379/0"
    celery_result_backend: str = "redis://127.0.0.1:6379/1"

    # ---- 天气 ------------------------------------------------------------ #
    redis_url: str = ""
    weather_cache_ttl: int = 30 * 60  # 03：缓存 30 分钟
    # "" 走真实 Open Meteo；hot / rain 返回固定响应（04 验收要两组）
    weather_fixtures: str = ""
    weather_timeout: float = 6.0
    geocode_url: str = "https://geocoding-api.open-meteo.com/v1/search"
    forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    default_latitude: float = 31.2304
    default_longitude: float = 121.4737

    # ---- 多日规划 -------------------------------------------------------- #
    plan_max_adjust_rounds: int = 1  # 03：超限最多调整一次

    # ---- 文本模型（何梓森：意图路由；OpenAI 兼容） ---------------------- #
    text_api_key: str = ""  # 留空 = 不调模型，意图路由自动回退关键词规则
    text_base_url: str = "https://api.openai.com/v1"
    text_model: str = "gpt-4o-mini"
    text_timeout: float = 15.0
    # true = 强制关键词规则（演示 / 离线 / 单测）；false = 有密钥走模型，无密钥回退
    route_keyword_only: bool = False

    # ---- 复核实现选择 ---------------------------------------------------- #
    # auto   = backend/xuyufei-review 存在就用徐宇飞的真实复核，否则用内置 SQL 版
    # sql    = 强制用内置 SqlWardrobeReview
    # external = 强制用徐宇飞的 review.check（缺失时报错）
    review_backend: str = "auto"

    extra: dict = Field(default_factory=dict)

    # ---- 派生值 ---------------------------------------------------------- #
    @field_validator("job_backend")
    @classmethod
    def _check_backend(cls, value: str) -> str:
        allowed = {"inline", "polling", "celery"}
        text = (value or "").strip().lower()
        if text not in allowed:
            raise ValueError(f"XCLOSET_JOB_BACKEND 必须是 {sorted(allowed)} 之一")
        return text

    @field_validator("weather_fixtures")
    @classmethod
    def _check_fixtures(cls, value: str) -> str:
        allowed = {"", "hot", "rain", "off"}
        text = (value or "").strip().lower()
        if text not in allowed:
            raise ValueError("XCLOSET_WEATHER_FIXTURES 必须是 ''/hot/rain/off 之一")
        return text

    @field_validator("review_backend")
    @classmethod
    def _check_review_backend(cls, value: str) -> str:
        allowed = {"auto", "sql", "external"}
        text = (value or "auto").strip().lower()
        if text not in allowed:
            raise ValueError("XCLOSET_REVIEW_BACKEND 必须是 auto/sql/external 之一")
        return text

    @property
    def runtime_dir(self) -> Path:
        return _default_runtime_dir()

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.runtime_dir / 'xcloset.db').as_posix()}"

    @property
    def resolved_media_root(self) -> Path:
        if self.media_root:
            return Path(self.media_root).expanduser()
        return _default_runtime_dir().parent / "uploads"

    @property
    def user_whitelist(self) -> tuple[str, ...]:
        return tuple(
            item.strip() for item in self.preset_users.split(",") if item.strip()
        )

    @property
    def uses_sqlite(self) -> bool:
        return self.resolved_database_url.startswith("sqlite")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程级配置单例（测试里用 ``Settings(...)`` 直接构造覆盖）。"""
    return Settings()
