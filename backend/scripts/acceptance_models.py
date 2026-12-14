"""真实模型接入验收：一句话看清「本机现在跑的是真模型还是规则兜底」。

    cd backend
    python scripts/acceptance_models.py                       # 体检 + 文本/视觉探针
    python scripts/acceptance_models.py --full                # 再加一条完整 HTTP 链路
    python scripts/acceptance_models.py --output ../docs/delivery/2026-12-14-models

背景
====
项目在离线环境会自动回退到规则实现（识别=启发式、推荐=规则、上下文=规则），
这样「一条命令就能跑」。但回退态无法代表完整能力，评审时也容易把演示当成上限。
本脚本做两件事：

1. **能力矩阵**：把 ``/healthz`` 同源的配置结论打出来（每项是 model 还是 rule）；
2. **真实往返探针**：对**已配置**的能力发一次真实请求并校验返回结构；
   ``--full`` 还会走一条完整的 HTTP 链路（上传 → 识别 → 确认入库 → 生成搭配）。

判定规则（也是退出码的依据）：
    * 已配置但探测失败 → 该能力判 FAIL，进程退出码 1；
    * 未配置 → 判 ``not-configured``，不算失败（离线演示是合法形态）；
    * 回执写到 ``--output``，**不含任何密钥**，可直接作为验收证据提交。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
import traceback
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Sequence

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from app.core.config import Settings  # noqa: E402

__all__ = ["main", "probe_text", "probe_vision", "run_full_flow", "capability_matrix"]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def capability_matrix(settings: Settings) -> dict[str, str]:
    """与 ``GET /healthz`` 的 ``capabilities`` 同源的结论。"""
    return {
        "recognition": "model" if settings.vision_enabled else "heuristic",
        "recommendation": settings.recommendation_backend,
        "context": settings.context_backend,
        "visual_review": "model" if settings.visual_review_enabled else "off",
        "trend_search": settings.trend_search_backend,
        "trend_extraction": settings.trend_extraction_backend,
        "tryon": settings.tryon_provider,
        "intent_route": "rule" if (settings.route_keyword_only or not settings.text_api_key) else "model",
    }


def _record(results: list[dict[str, Any]], name: str, status: str, **evidence: Any) -> None:
    results.append({"capability": name, "status": status, "at": _now(), **evidence})
    print(f"  [{status:>15}] {name:<16} " + " ".join(f"{k}={v}" for k, v in evidence.items()))


async def probe_text(settings: Settings, results: list[dict[str, Any]]) -> None:
    """文本模型往返：要求模型按 JSON 回复，并校验能被解析。"""
    if not settings.text_api_key:
        _record(results, "text", "not-configured", hint="设置 XCLOSET_TEXT_API_KEY / BASE_URL / MODEL")
        return

    from app.integration.model_gateway import ModelGateway

    started = time.perf_counter()
    try:
        gateway = ModelGateway.from_settings(settings, "text")
        raw = await gateway.complete_json(
            '只输出一个 JSON 对象，不要任何解释：{"ok": true, "style": "简约"}'
        )
        parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("模型没有返回 JSON 对象")
        _record(
            results, "text", "pass",
            model=settings.text_model,
            elapsed_s=round(time.perf_counter() - started, 2),
            keys=sorted(parsed),
        )
    except Exception as exc:  # noqa: BLE001 - 验收脚本要把任何失败都记进回执
        _record(results, "text", "fail", error=f"{type(exc).__name__}: {exc}")


async def probe_route(settings: Settings, results: list[dict[str, Any]]) -> None:
    """意图路由往返：确认「有没有真的用模型抽参数」。"""
    from app.hezisen import routing
    from app.shared.models import AssistantAction

    started = time.perf_counter()
    engine = "rule" if (settings.route_keyword_only or not settings.text_api_key) else "model"
    try:
        action, arguments = await routing.classify("明天上海见客户穿什么", None, settings)
        status = "pass" if action is AssistantAction.recommend else "fail"
        _record(
            results, "intent_route", status,
            engine=engine,
            action=action.value,
            arguments=arguments if isinstance(arguments, dict) else {},
            elapsed_s=round(time.perf_counter() - started, 2),
        )
    except Exception as exc:  # noqa: BLE001
        _record(results, "intent_route", "fail", engine=engine, error=f"{type(exc).__name__}: {exc}")


async def probe_vision(settings: Settings, results: list[dict[str, Any]]) -> None:
    """视觉模型往返：真实发一张服装图，校验返回的标签结构。"""
    if not settings.vision_enabled:
        _record(
            results, "vision", "not-configured",
            hint="设置 XCLOSET_VISION_API_KEY / BASE_URL / MODEL",
        )
        return

    from app.liuboyuan.images import Image
    from app.liuboyuan.vision_api import build_vision_analyzer
    from app.liuboyuan.recognition import CATEGORIES, WARMTH_LEVELS
    from seed_demo import GarmentSpec, generate_garment_image

    started = time.perf_counter()
    try:
        content = generate_garment_image(GarmentSpec("top", "white", "light", style_tags=["minimal"]))
        analyzer = build_vision_analyzer(settings)
        tags = await analyzer.analyze_garment(
            Image(image_id="img_probe", image_url="/probe.jpg"), content
        )
        category = str(tags.get("category", ""))
        color = str(tags.get("color", "")).strip()
        warmth = tags.get("warmth")
        if category not in CATEGORIES or not color:
            raise ValueError(f"标签不可用：category={category!r} color={color!r}")
        if warmth is not None and warmth not in WARMTH_LEVELS:
            raise ValueError(f"warmth 不在枚举内：{warmth!r}")
        _record(
            results, "vision", "pass",
            model=settings.vision_model,
            category=category,
            color=color,
            warmth=warmth,
            style_tags=list(tags.get("style_tags") or [])[:4],
            elapsed_s=round(time.perf_counter() - started, 2),
        )
    except Exception as exc:  # noqa: BLE001
        _record(results, "vision", "fail", error=f"{type(exc).__name__}: {exc}")


async def run_full_flow(settings: Settings, results: list[dict[str, Any]]) -> None:
    """完整 HTTP 链路：上传 → 识别 → 确认入库 → 生成搭配（全部走真实应用）。"""
    from fastapi.testclient import TestClient
    from seed_demo import GarmentSpec, generate_garment_image

    from app.main import create_app

    started = time.perf_counter()
    try:
        conf = Settings(
            job_backend="inline",
            weather_fixtures=settings.weather_fixtures or "hot",
            **{
                key: getattr(settings, key)
                for key in (
                    "vision_api_key", "vision_base_url", "vision_model", "vision_timeout",
                    "text_api_key", "text_base_url", "text_model", "text_timeout",
                    "recommendation_backend", "context_backend", "trend_extraction_backend",
                    "visual_review_enabled", "review_backend",
                )
            },
        )
        application = create_app(conf, start_worker=False)
        headers = {"X-User-Id": "u_1"}
        with TestClient(application) as client:
            # ① 上传 + 识别
            content = generate_garment_image(GarmentSpec("top", "navy", "medium", style_tags=["business"]))
            upload = client.post(
                "/api/v1/images",
                headers=headers,
                files={"file": ("probe.jpg", content, "image/jpeg")},
            )
            upload.raise_for_status()
            image_id = upload.json()["data"]["image_id"]
            analyze = client.post(
                "/api/v1/garments:analyze",
                headers={**headers, "Idempotency-Key": f"probe-{image_id}"},
                json={"image_id": image_id},
            )
            analyze.raise_for_status()
            job = _wait_job(client, headers, analyze.json()["data"]["job_id"])
            if job["status"] != "succeeded":
                raise RuntimeError(f"识别任务失败：{job.get('error')}")
            tags = job["result"]["tags"]

            # ② 确认入库（外套与鞋各补一件，保证能配成完整搭配）
            client.post(
                "/api/v1/garments", headers=headers,
                json={"image_id": image_id, "tags": tags},
            ).raise_for_status()
            for category, color, style in (
                ("bottom", "black", ["business", "minimal"]),
                ("shoes", "black", ["business"]),
            ):
                piece = generate_garment_image(GarmentSpec(category, color, "medium", style_tags=style))
                extra = client.post(
                    "/api/v1/images", headers=headers,
                    files={"file": ("probe.jpg", piece, "image/jpeg")},
                ).json()["data"]
                client.post(
                    "/api/v1/garments", headers=headers,
                    json={
                        "image_id": extra["image_id"],
                        "tags": {
                            "category": category, "color": color, "warmth": "medium",
                            "style_tags": style,
                        },
                    },
                ).raise_for_status()

            # ③ 生成搭配
            recommend = client.post(
                "/api/v1/recommendations",
                headers={**headers, "Idempotency-Key": "probe-recommend"},
                json={
                    "city": "上海",
                    "date": (date.today() + timedelta(days=1)).isoformat(),
                    "scene": "business",
                },
            )
            recommend.raise_for_status()
            recommend_job = _wait_job(client, headers, recommend.json()["data"]["job_id"])
            if recommend_job["status"] != "succeeded":
                raise RuntimeError(f"推荐任务失败：{recommend_job.get('error')}")
            outfits = recommend_job["result"]["outfits"]
            if not outfits:
                raise ValueError("推荐结果为空")
            _record(
                results, "full_flow", "pass",
                engine="model" if (conf.vision_enabled or conf.recommendation_backend == "model") else "rule",
                recognized=tags.get("category"),
                outfits=len(outfits),
                first_reason=(outfits[0].get("reason") or "")[:60],
                elapsed_s=round(time.perf_counter() - started, 2),
            )
    except Exception as exc:  # noqa: BLE001
        _record(results, "full_flow", "fail", error=f"{type(exc).__name__}: {exc}")
        traceback.print_exc(limit=3)


def _wait_job(client: Any, headers: dict[str, str], job_id: str, timeout: float = 120.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    payload = client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["data"]
    while payload["status"] in ("queued", "running") and time.time() < deadline:
        time.sleep(0.05)
        payload = client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["data"]
    return payload


def _write_receipt(output: Path, settings: Settings, results: list[dict[str, Any]]) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    receipt = {
        "generated_at": _now(),
        "capabilities": capability_matrix(settings),
        "results": results,
        # 只记录「配置了什么」的指纹，不记录密钥本身
        "config_fingerprint": {
            "text_base_url": settings.text_base_url,
            "text_model": settings.text_model,
            "text_key_sha256_8": hashlib.sha256(
                settings.text_api_key.encode("utf-8")
            ).hexdigest()[:8] if settings.text_api_key else "",
            "vision_base_url": settings.vision_base_url,
            "vision_model": settings.vision_model,
            "vision_key_sha256_8": hashlib.sha256(
                settings.vision_api_key.get_secret_value().encode("utf-8")
            ).hexdigest()[:8] if settings.vision_enabled else "",
            "route_keyword_only": settings.route_keyword_only,
        },
        "verdict": _verdict(results),
    }
    path = output / "model-acceptance.json"
    path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _verdict(results: list[dict[str, Any]]) -> str:
    """FAIL 优先；有任一探针真的走了模型且通过 → ``REAL_MODEL``；否则 ``OFFLINE_ONLY``。"""
    if any(item["status"] == "fail" for item in results):
        return "FAIL"
    real = [
        item for item in results
        if item["status"] == "pass" and item.get("engine") == "model"
    ]
    if real:
        return "REAL_MODEL"
    return "OFFLINE_ONLY"


async def _run(args: argparse.Namespace) -> int:
    settings = Settings()
    print(f"X Closet 模型验收 · {_now()}")
    print(f"配置文件：{Path('.env').resolve() if Path('.env').exists() else '（未找到 .env，使用环境变量/默认值）'}")
    print("\n能力矩阵：")
    for name, value in capability_matrix(settings).items():
        print(f"  {name:<16} {value}")

    results: list[dict[str, Any]] = []
    print("\n真实往返探针：")
    await probe_text(settings, results)
    await probe_route(settings, results)
    await probe_vision(settings, results)
    if args.full:
        await run_full_flow(settings, results)

    verdict = _verdict(results)
    print(f"\n判定：{verdict}")
    if verdict == "OFFLINE_ONLY":
        print("  本次没有走真实模型：这是合法的离线演示形态，但**不能**代表项目完整能力。")
        print("  要跑真实模型，参考 backend/.env.local-model.example（Ollama 本机 / 中转站两种）。")
    elif verdict == "REAL_MODEL":
        print("  至少一条链路确实调用了真实模型并通过结构校验。")
    path = _write_receipt(Path(args.output), settings, results)
    print(f"回执：{path}")
    return 1 if verdict == "FAIL" else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X Closet 真实模型接入验收")
    parser.add_argument(
        "--output", default="../docs/delivery/model-acceptance",
        help="回执输出目录（默认 docs/delivery/model-acceptance）",
    )
    parser.add_argument("--full", action="store_true", help="额外跑一条完整 HTTP 链路")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
