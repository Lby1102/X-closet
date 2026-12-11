from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4


BASE = os.getenv("XCLOSET_API_URL", "http://127.0.0.1:8000").rstrip("/")
USER = "u_fx_review"
DB_PATH = os.getenv("XCLOSET_TASK_DB", "runtime/tasks.sqlite3")


def request(method: str, path: str, *, body=None, key=None):
    headers = {"X-User-Id": USER, "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def saved_count() -> int:
    path = Path(DB_PATH)
    if not path.is_absolute():
        path = Path.cwd() / path
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT COUNT(*) FROM saved_resources WHERE user_id=? AND resource_type='recommendation'",
            (USER,),
        ).fetchone()[0]


def run_case(case: str, expected_status: str, expected_delta: int) -> dict:
    before = saved_count()
    status, submitted = request(
        "POST", "/api/v1/recommendations",
        body={"city": "上海", "date": "2026-05-18", "scene": "commute", "request": f"FIXTURE:{case}"},
        key=f"acceptance-{case.lower()}-{uuid4().hex[:8]}",
    )
    if status != 202:
        raise RuntimeError(f"{case}: expected HTTP 202, got {status}: {submitted}")
    submitted_data = submitted["data"]
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        poll_status, receipt = request("GET", f"/api/v1/jobs/{submitted_data['job_id']}")
        if poll_status != 200:
            raise RuntimeError(f"{case}: job poll failed: {receipt}")
        job = receipt["data"]
        if job["status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.25)
    else:
        raise TimeoutError(f"{case}: worker did not finish within 45 seconds")

    after = saved_count()
    delta = after - before
    if job["status"] != expected_status or delta != expected_delta:
        raise AssertionError(f"{case}: status={job['status']} saves={delta}, expected {expected_status}/{expected_delta}")
    if case == "FAIL" and (job["error"] or {}).get("code") != "NO_VALID_OUTFIT":
        raise AssertionError(f"FAIL: expected NO_VALID_OUTFIT, got {job['error']}")
    if case != "FAIL":
        recommendation_id = job["result"]["recommendation_id"]
        get_status, saved = request("GET", f"/api/v1/recommendations/{recommendation_id}")
        if get_status != 200:
            raise AssertionError(f"{case}: successful result was not persisted: {saved}")
    return {
        "case": case,
        "submit_request_id": submitted["request_id"],
        "job_id": job["job_id"],
        "poll_request_id": receipt["request_id"],
        "status": job["status"],
        "error": job["error"],
        "recommendation_saves": delta,
    }


def main() -> None:
    cases = [
        run_case("PASS", "succeeded", 1),
        run_case("REVISE", "succeeded", 1),
        run_case("FAIL", "failed", 0),
    ]
    print(json.dumps(cases, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
