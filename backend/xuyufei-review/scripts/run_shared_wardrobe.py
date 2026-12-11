"""Verify review.check against main's shared, in-memory wardrobe service.

This is an executable integration receipt, not a SQL/HTTP/vision acceptance test.
Run in a separate process from the legacy recommendation tests: both backends
currently use an ``app`` package in different directories.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import struct
import subprocess
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

REVIEW_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REVIEW_ROOT.parent
REPO_ROOT = BACKEND_ROOT.parent
for directory in (REVIEW_ROOT, BACKEND_ROOT):
    sys.path.insert(0, str(directory))

import review  # noqa: E402
from app.liuboyuan.container import build_services  # noqa: E402
from app.liuboyuan.wardrobe import GarmentNotFound  # noqa: E402

BASELINE = "1240ec0b0c5af2dc2f6aacdf2bb231364700d85f"
MISSING_REASON = "当前用户的已确认衣橱中没有这件单品，请从该衣橱选择替代单品。"


def synthetic_png() -> bytes:
    """A valid, generated 1x1 RGB PNG; no real photograph or recognition model."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\x60\x80\xa0"))
        + chunk(b"IEND", b"")
    )


def git_output(*args: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), *args], text=True, encoding="utf-8"
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


async def receipt() -> dict:
    user_a, user_b = "u_review_a", "u_review_b"
    # This is the sole container creation. API and review reuse its wardrobe.
    services = build_services(users=(user_a, user_b))
    png = synthetic_png()
    pending = await services.images.add(user_a, png, content_type="image/png")
    before_confirmation = await services.wardrobe.list(user_a)
    created = []

    async def confirm(user_id: str, category: str, color: str) -> dict:
        image = await services.images.add(user_id, png, content_type="image/png")
        body = {
            "image_id": image.image_id,
            "tags": {
                "category": category, "color": color,
                "warmth": "light", "style_tags": ["casual"],
            },
        }
        response = await services.api.create_garment(user_id, body)
        created.append({
            "user_id": user_id, "input": body,
            "status_code": response.status_code, "response": response.body,
        })
        if response.status_code != 201:
            raise RuntimeError(f"confirmation failed: {created[-1]!r}")
        return response.body["data"]

    own = [
        await confirm(user_a, "top", "blue"),
        await confirm(user_a, "bottom", "black"),
        await confirm(user_a, "shoes", "white"),
    ]
    foreign = await confirm(user_b, "shoes", "gray")
    own_ids = [item["garment_id"] for item in own]
    foreign_id = foreign["garment_id"]
    listed_a = await services.api.list_garments(user_a)
    listed_b = await services.api.list_garments(user_b)
    records_a = [item.model_dump(mode="json") for item in await services.wardrobe.list(user_a)]
    records_b = [item.model_dump(mode="json") for item in await services.wardrobe.list(user_b)]
    api_ids_a = [item["garment_id"] for item in listed_a.body.get("data", {}).get("items", [])]
    api_ids_b = [item["garment_id"] for item in listed_b.body.get("data", {}).get("items", [])]
    loader_calls = []

    async def load_confirmed(user_id: str):
        # Thin observation wrapper only; no fixture/candidate wardrobe returned.
        records = await services.wardrobe.list(user_id)
        loader_calls.append({
            "user_id": user_id,
            "garment_ids": [item.garment_id for item in records],
        })
        return records

    weather = {"apparent_temp_c": 23, "rain_probability": 10, "wind_kph": 8}
    profile = {"explicit": {"liked_styles": ["casual"], "avoid_tags": []}}
    cases = {
        "A_pass_own_confirmed": {
            "input": {
                "user_id": user_a,
                "draft": {"outfits": [{"garment_ids": own_ids, "reason": "本人已确认单品"}]},
                "weather": weather, "profile": profile,
            },
            "expected": {"passed": True, "issues": []},
        },
        "B_reject_other_users_garment": {
            "input": {
                "user_id": user_a,
                "draft": {"outfits": [{
                    "garment_ids": own_ids[:2] + [foreign_id],
                    "reason": "用另一用户已确认鞋子验证隔离",
                }]},
                "weather": weather, "profile": profile,
            },
            "expected": {"passed": False, "issues": [{
                "garment_id": foreign_id, "reason": MISSING_REASON,
            }]},
        },
    }
    review.configure_confirmed_wardrobe_loader(load_confirmed)
    try:
        for case in cases.values():
            case["actual"] = (await review.check(**case["input"])).model_dump(mode="json")
            case["matches"] = case["actual"] == case["expected"]
    finally:
        review.clear_confirmed_wardrobe_loader()

    isolation = []
    for user_id, garment_id in ((user_b, own_ids[0]), (user_a, foreign_id)):
        try:
            found = await services.wardrobe.get(user_id, garment_id)
        except GarmentNotFound as exc:
            isolation.append({
                "user_id": user_id, "garment_id": garment_id,
                "status_code": exc.status_code, "code": exc.code,
            })
        else:
            isolation.append({
                "user_id": user_id, "garment_id": garment_id,
                "unexpected_record": found.model_dump(mode="json"),
            })

    checks = {
        "uploaded_image_alone_does_not_confirm_garment": before_confirmation == [],
        "all_four_confirmations_return_201": len(created) == 4 and all(
            item["status_code"] == 201 for item in created
        ),
        "user_a_service_list_is_exactly_own_confirmed_ids":
            {item["garment_id"] for item in records_a} == set(own_ids),
        "user_b_service_list_is_exactly_own_confirmed_ids":
            [item["garment_id"] for item in records_b] == [foreign_id],
        "user_a_api_list_matches_confirmed_ids":
            listed_a.status_code == 200 and set(api_ids_a) == set(own_ids),
        "user_b_api_list_matches_confirmed_ids":
            listed_b.status_code == 200 and api_ids_b == [foreign_id],
        "unconfirmed_image_excluded_from_both_wardrobes": all(
            item["image_id"] != pending.image_id for item in records_a + records_b
        ),
        "review_loads_requested_user_for_both_calls":
            [item["user_id"] for item in loader_calls] == [user_a, user_a],
        "review_sees_same_ids_as_api_query": len(loader_calls) == 2 and all(
            set(item["garment_ids"]) == set(api_ids_a) for item in loader_calls
        ),
        "case_a_matches_exact_response": cases["A_pass_own_confirmed"]["matches"],
        "case_b_matches_exact_response": cases["B_reject_other_users_garment"]["matches"],
        "different_users_wardrobes_are_disjoint": set(api_ids_a).isdisjoint(api_ids_b),
        "cross_user_get_returns_404_in_both_directions": all(
            item.get("status_code") == 404 and item.get("code") == "GARMENT_NOT_FOUND"
            for item in isolation
        ),
        "review_does_not_change_either_wardrobe":
            [item.model_dump(mode="json") for item in await services.wardrobe.list(user_a)] == records_a
            and [item.model_dump(mode="json") for item in await services.wardrobe.list(user_b)] == records_b,
    }
    return {
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "baseline": BASELINE,
        "source_commit": git_output("rev-parse", "HEAD"),
        "source_status": git_output("status", "--porcelain"),
        "python": platform.python_version(),
        "mode": {
            "container": "app.liuboyuan.container.build_services (one instance)",
            "wardrobe_loader": "same services.wardrobe.list, observation wrapper only",
            "storage": "in-memory image and garment stores; process-local",
            "image": "generated valid 1x1 PNG, no real photo",
            "image_sha256": hashlib.sha256(png).hexdigest(),
            "weather": "fixed input, no external provider",
            "review": "actual rule-based review.check; no vision model",
            "transport": "in-process Python/API calls, not HTTP or Worker",
            "default_service_configuration_changed": False,
        },
        "unconfirmed_image": pending.model_dump(mode="json"),
        "confirmations": created,
        "wardrobe_queries": {
            user_a: {"service_records": records_a, "api_status": listed_a.status_code, "api_body": listed_a.body},
            user_b: {"service_records": records_b, "api_status": listed_b.status_code, "api_body": listed_b.body},
        },
        "review_loader_calls": loader_calls,
        "cases": cases,
        "cross_user_get": isolation,
        "checks": checks,
        "all_checks_passed": all(checks.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the full JSON receipt here")
    args = parser.parse_args()
    result = asyncio.run(receipt())
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if result["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
