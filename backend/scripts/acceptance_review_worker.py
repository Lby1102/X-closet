"""Run the three recommendation review scenarios through separate API/Worker processes.

Run from ``backend/`` after configuring an empty/dedicated PostgreSQL database named
``xcloset_acceptance`` in ``.env``. Both child processes receive the same database URL.
The script only adds rows under a unique user and never deletes database records.
"""

from __future__ import annotations

import base64
import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.config import get_settings

API_HOST = "127.0.0.1"
API_PORT = 8000
API_URL = f"http://{API_HOST}:{API_PORT}"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII="
)
REVIEW_LOG_MARKER = "review call backend=xuyufei-review"
EXPECTED = {
    "PASS": {"status": "succeeded", "review_calls": 1, "recommendations": 1, "outfits": 1},
    "REVISE": {"status": "succeeded", "review_calls": 2, "recommendations": 1, "outfits": 1},
    "FAIL": {"status": "failed", "review_calls": 2, "recommendations": 0, "outfits": 0},
}


def _count_rows(engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: int(connection.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0)
            for table in ("recommendations", "outfits")
        }


def _review_log_count(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(REVIEW_LOG_MARKER in line for line in path.read_text(encoding="utf-8", errors="replace").splitlines())


def _api_json(client: httpx.Client, method: str, path: str, *, expected: int, **kwargs: Any) -> dict[str, Any]:
    response = client.request(method, f"{API_URL}{path}", **kwargs)
    if response.status_code != expected:
        body = response.text[:500]
        raise RuntimeError(f"{method} {path}: HTTP {response.status_code}, expected {expected}; {body}")
    return response.json().get("data", {})


def _wait_job(client: httpx.Client, headers: dict[str, str], job_id: str, timeout: float = 60) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = _api_json(client, "GET", f"/api/v1/jobs/{job_id}", expected=200, headers=headers)
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(0.1)
    raise TimeoutError(f"Job {job_id} did not finish within {timeout:g}s")


def _wait_api(process: subprocess.Popen, log_path: Path, timeout: float = 30) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2) as client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"API exited with code {process.returncode}; inspect {log_path}")
            try:
                response = client.get(f"{API_URL}/healthz")
                if response.status_code == 200:
                    return response.json()
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise TimeoutError(f"API did not become ready; inspect {log_path}")


def _stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _seed_wardrobe(client: httpx.Client, headers: dict[str, str]) -> tuple[list[str], str]:
    ids: list[str] = []
    image_ids: list[str] = []
    for category in ("top", "bottom", "shoes"):
        uploaded = _api_json(
            client,
            "POST",
            "/api/v1/images",
            expected=201,
            headers=headers,
            files={"file": (f"review-{category}.png", PNG, "image/png")},
        )
        image_id = uploaded["image_id"]
        image_ids.append(image_id)
        garment = _api_json(
            client,
            "POST",
            "/api/v1/garments",
            expected=201,
            headers=headers,
            json={
                "image_id": image_id,
                "tags": {
                    "category": category,
                    "color": "white",
                    "warmth": "light",
                    "style_tags": ["minimal"],
                },
            },
        )
        ids.append(garment["garment_id"])
    return ids, image_ids[0]


def _database_url(override: str | None = None) -> str:
    url = (override or os.environ.get("XCLOSET_DATABASE_URL", "")).strip()
    if not url:
        url = get_settings().resolved_database_url
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise RuntimeError("XCLOSET_DATABASE_URL must point to PostgreSQL")
    if parsed.database != "xcloset_acceptance":
        raise RuntimeError(
            "Safety check: use a dedicated database named xcloset_acceptance; "
            "do not run acceptance migrations against the postgres maintenance database."
        )
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="Dedicated PostgreSQL URL; omitted to read backend/.env")
    args = parser.parse_args(argv)
    database_url = _database_url(args.database_url)
    parsed_url = make_url(database_url)
    run_id = uuid.uuid4().hex[:12]
    user_id = f"u_review_{run_id}"
    run_dir = BACKEND / "runtime" / f"review-worker-acceptance-{run_id}"
    run_dir.mkdir(parents=True, exist_ok=False)
    api_log = run_dir / "api.log"
    worker_log = run_dir / "worker.log"
    migration_log = run_dir / "migration.log"

    env = os.environ.copy()
    env.update(
        {
            "XCLOSET_DATABASE_URL": database_url,
            "XCLOSET_JOB_BACKEND": "polling",
            "XCLOSET_REVIEW_BACKEND": "external",
            "XCLOSET_REVIEW_SCENARIO_STYLIST": "true",
            "XCLOSET_WEATHER_FIXTURES": "hot",
            "XCLOSET_PRESET_USERS": user_id,
            "XCLOSET_MEDIA_ROOT": str(run_dir / "uploads"),
        }
    )

    with migration_log.open("w", encoding="utf-8") as migration_stream:
        migration = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            env=env,
            stdout=migration_stream,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=180,
        )
    if migration.returncode:
        raise RuntimeError(f"Alembic migration failed (exit {migration.returncode}); inspect {migration_log}")

    engine = create_engine(database_url, pool_pre_ping=True)
    api_process = None
    worker_process = None
    api_stream = api_log.open("w", encoding="utf-8")
    worker_stream = worker_log.open("w", encoding="utf-8")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    api_command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", API_HOST, "--port", str(API_PORT)]
    worker_command = [sys.executable, "-m", "app.guozijun.worker", "--loop"]

    try:
        api_process = subprocess.Popen(
            api_command,
            cwd=BACKEND,
            env=env,
            stdout=api_stream,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        health = _wait_api(api_process, api_log)
        if health.get("job_backend") != "polling" or health.get("assembly", {}).get("review") != "ExternalReview":
            raise RuntimeError(f"API assembly mismatch: {health}")
        if health.get("handlers", {}).get("recommendation") != "tangruibin":
            raise RuntimeError(f"Recommendation handler mismatch: {health}")

        worker_process = subprocess.Popen(
            worker_command,
            cwd=BACKEND,
            env=env,
            stdout=worker_stream,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )

        headers = {"X-User-Id": user_id}
        scenarios: list[dict[str, Any]] = []
        with httpx.Client(timeout=20) as client:
            garment_ids, person_image_id = _seed_wardrobe(client, headers)
            for case, expected in EXPECTED.items():
                before = _count_rows(engine)
                review_before = _review_log_count(worker_log)
                idem_key = f"{run_id}-{case.lower()}"
                job_submission = _api_json(
                    client,
                    "POST",
                    "/api/v1/recommendations",
                    expected=202,
                    headers={**headers, "Idempotency-Key": idem_key},
                    json={
                        "city": "上海",
                        "date": datetime.now().date().isoformat(),
                        "scene": "commute",
                        "request": f"FIXTURE:{case}",
                    },
                )
                job = _wait_job(client, headers, job_submission["job_id"])
                review_after = _review_log_count(worker_log)
                after = _count_rows(engine)
                review_count = review_after - review_before
                if job["status"] != expected["status"]:
                    raise AssertionError(f"{case}: unexpected Job status/error: {job}")
                if review_count != expected["review_calls"]:
                    raise AssertionError(f"{case}: expected {expected['review_calls']} review calls, observed {review_count}")
                deltas = {key: after[key] - before[key] for key in before}
                if deltas != {"recommendations": expected["recommendations"], "outfits": expected["outfits"]}:
                    raise AssertionError(f"{case}: unexpected SQL deltas: {deltas}")

                scenario: dict[str, Any] = {
                    "case": case,
                    "job_id": job["job_id"],
                    "job_status": job["status"],
                    "job_error": job.get("error"),
                    "review_calls": review_count,
                    "rows_before": before,
                    "rows_after": after,
                    "row_deltas": deltas,
                }
                if expected["status"] == "succeeded":
                    result = job["result"]
                    recommendation_id = result["recommendation_id"]
                    outfit_ids = [outfit["outfit_id"] for outfit in result["outfits"]]
                    readback = _api_json(
                        client,
                        "GET",
                        f"/api/v1/recommendations/{recommendation_id}",
                        expected=200,
                        headers=headers,
                    )
                    if readback != result or len(outfit_ids) != 1:
                        raise AssertionError(f"{case}: GET recommendation differs from Job result")
                    with engine.connect() as connection:
                        snapshot = connection.execute(
                            text("SELECT weather_snapshot FROM recommendations WHERE recommendation_id=:id"),
                            {"id": recommendation_id},
                        ).scalar_one()
                    if snapshot.get("city") != "上海" or snapshot.get("date") != datetime.now().date().isoformat():
                        raise AssertionError(f"{case}: unexpected saved weather snapshot")
                    scenario["recommendation_id"] = recommendation_id
                    scenario["outfit_ids"] = outfit_ids
                    scenario["get_readback"] = readback
                    scenario["weather_snapshot"] = snapshot

                    if case == "PASS":
                        feedback = _api_json(
                            client,
                            "POST",
                            "/api/v1/feedback",
                            expected=201,
                            headers={**headers, "Idempotency-Key": f"{run_id}-feedback"},
                            json={"outfit_id": outfit_ids[0], "action": "like"},
                        )
                        feedback_job = _wait_job(client, headers, feedback["memory_job_id"])
                        tryon = _api_json(
                            client,
                            "POST",
                            "/api/v1/tryons",
                            expected=202,
                            headers={**headers, "Idempotency-Key": f"{run_id}-tryon"},
                            json={
                                "person_image_id": person_image_id,
                                "outfit_id": outfit_ids[0],
                                "garment_id": garment_ids[0],
                            },
                        )
                        tryon_job = _wait_job(client, headers, tryon["job_id"])
                        if feedback_job["status"] != "succeeded" or tryon_job["status"] != "succeeded":
                            raise AssertionError("Feedback or try-on could not resolve the saved outfit")
                        scenario["feedback"] = {"http": 201, "job_status": feedback_job["status"]}
                        scenario["tryon"] = {"http": 202, "job_status": tryon_job["status"]}
                scenarios.append(scenario)

        api_stream.flush()
        worker_stream.flush()
        api_text = api_log.read_text(encoding="utf-8", errors="replace")
        if "后台 Worker 已启动" in api_text:
            raise AssertionError("API process unexpectedly started an in-process Worker")

        receipt = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "database": {
                "dialect": parsed_url.get_backend_name(),
                "host": parsed_url.host,
                "port": parsed_url.port,
                "database": parsed_url.database,
                "same_url_for_api_and_worker": True,
            },
            "configuration": {
                "api_command": "python -m uvicorn app.main:app --host 127.0.0.1 --port 8000",
                "worker_command": "python -m app.guozijun.worker --loop",
                "job_backend": "polling",
                "review_backend": "external",
                "review_scenario_stylist": True,
                "weather_fixture": "hot",
                "api_health": health,
            },
            "user_id": user_id,
            "seeded_garment_ids": garment_ids,
            "scenarios": scenarios,
            "api_log": str(api_log),
            "worker_log": str(worker_log),
        }
        receipt_path = run_dir / "receipt.json"
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        print(f"\nReceipt saved to {receipt_path}")
        return 0
    finally:
        _stop(worker_process)
        _stop(api_process)
        api_stream.close()
        worker_stream.close()
        engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        message = str(exc)
        url = os.environ.get("XCLOSET_DATABASE_URL", "")
        if url:
            message = message.replace(url, "<XCLOSET_DATABASE_URL>")
        print(f"Acceptance failed: {type(exc).__name__}: {message}", file=sys.stderr)
        raise SystemExit(1) from None
