"""测试公共设施：每个用例一套独立的 SQLite + 本地存储。

用 ``app_client()`` 起一个真正的 FastAPI 应用（含中间件、异常处理器、静态挂载），
所有断言都走 HTTP，不做"内部函数白盒" —— 这样测的才是 02 的契约本身。
"""

from __future__ import annotations

import shutil
import tempfile
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, Iterator

from PIL import Image as PillowImage

from app.core.config import Settings

def image_bytes(format: str, size: tuple[int, int] = (32, 24)) -> bytes:
    """可完整解码的合成图片，避免用伪文件头掩盖上传契约问题。"""
    stream = BytesIO()
    with PillowImage.new("RGB", size, "white") as image:
        image.save(stream, format=format)
    return stream.getvalue()


JPEG = image_bytes("JPEG")
PNG = image_bytes("PNG")

USER = "u_1"
OTHER = "u_2"
HEADERS = {"X-User-Id": USER}


def headers(user: str = USER, **extra: str) -> dict[str, str]:
    return {"X-User-Id": user, **extra}


@contextmanager
def app_client(**overrides: Any) -> Iterator[tuple[Any, Any]]:
    """构造一个隔离的应用，产出 ``(TestClient, FastAPI)``。"""
    tmp = Path(tempfile.mkdtemp(prefix="xcloset_test_"))
    conf: dict[str, Any] = {
        "job_backend": "inline",
        "weather_fixtures": "hot",
        "database_url": f"sqlite:///{(tmp / 'test.db').as_posix()}",
        "media_root": str(tmp / "uploads"),
        "preset_users": "u_1,u_2",
    }
    conf.update(overrides)
    settings = Settings(**conf)

    from fastapi.testclient import TestClient

    from app.main import create_app

    application = create_app(settings, start_worker=False)
    try:
        with TestClient(application) as client:
            yield client, application
    finally:
        try:
            application.state.services.close()
        except Exception:  # pragma: no cover - lifespan 已经关过
            pass
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 常用动作
# --------------------------------------------------------------------------- #
def upload(client: Any, data: bytes = JPEG, *, user: str = USER, name: str = "a.jpg"):
    return client.post(
        "/api/v1/images",
        headers=headers(user),
        files={"file": (name, data, "image/jpeg")},
    )


def upload_id(client: Any, data: bytes = JPEG, *, user: str = USER) -> str:
    response = upload(client, data, user=user)
    assert response.status_code == 201, response.text
    return response.json()["data"]["image_id"]


def add_garment(
    client: Any,
    image_id: str,
    *,
    category: str = "top",
    color: str = "white",
    warmth: str = "light",
    user: str = USER,
    **tags: Any,
) -> str:
    payload = {"category": category, "color": color, "warmth": warmth, **tags}
    response = client.post(
        "/api/v1/garments",
        headers=headers(user),
        json={"image_id": image_id, "tags": payload},
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["garment_id"]


def submit(
    client: Any,
    path: str,
    payload: dict[str, Any],
    *,
    key: str,
    user: str = USER,
    **kwargs: Any,
):
    return client.post(
        path, headers=headers(user, **{"Idempotency-Key": key}), json=payload, **kwargs
    )


def get_job(client: Any, job_id: str, *, user: str = USER) -> dict[str, Any]:
    response = client.get(f"/api/v1/jobs/{job_id}", headers=headers(user))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def wait_job(
    client: Any, job_id: str, *, user: str = USER, timeout: float = 10.0
) -> dict[str, Any]:
    """轮询到任务结束（inline 后端也要给事件循环一点时间跑后台任务）。"""
    deadline = time.time() + timeout
    job = get_job(client, job_id, user=user)
    while job["status"] in ("queued", "running") and time.time() < deadline:
        time.sleep(0.02)
        job = get_job(client, job_id, user=user)
    return job


def seed_wardrobe(client: Any, *, user: str = USER, warm: bool = False) -> list[str]:
    """造一套能配出完整搭配的衣橱（上装/下装/鞋 各两件）。"""
    warmth = "warm" if warm else "light"
    specs = [
        ("top", "white"),
        ("top", "black"),
        ("bottom", "navy"),
        ("bottom", "beige"),
        ("shoes", "white"),
        ("shoes", "black"),
    ]
    garment_ids = []
    for index, (category, color) in enumerate(specs):
        image_id = upload_id(client, JPEG, user=user)
        garment_ids.append(
            add_garment(
                client,
                image_id,
                category=category,
                color=color,
                warmth=warmth,
                user=user,
                style_tags=[f"style{index % 2}"],
            )
        )
    return garment_ids
