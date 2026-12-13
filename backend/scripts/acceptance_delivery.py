"""HTTP acceptance against an already running local X-Closet API and polling Worker.

Only httpx and Pillow are needed. No application imports or service startup occur.
Relative --output paths are resolved from backend/, inside its ignored runtime/.
Exit codes: 0 complete, 1 failed, 2 explicitly incomplete (--skip-plan).

The public API exposes profile_version through memory jobs, not a full Profile GET.
Two independent feedback jobs therefore establish a strictly newer profile version.
--real-tryon uploads runtime/delivery-private/synthetic-person.png and can incur
provider charges. Each mutation receives its own random Idempotency-Key. A lost
submission response must be reconciled with its receipt key before another run.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import time
import uuid
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

BACKEND = Path(__file__).resolve().parents[1]
RUNTIME = BACKEND / "runtime"
PERSON = RUNTIME / "delivery-private" / "synthetic-person.png"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
# Public tag writes strip whitespace, truncate text, and deduplicate style tags.
MAX_TAG_LENGTH = 40
MAX_STYLE_TAGS = 32


class AcceptanceFailure(Exception):
    """Contains only a local diagnostic or a sanitized API error code."""

    def __init__(self, code: str, request_id: str = "none") -> None:
        super().__init__(code)
        self.code = code
        self.request_id = request_id


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default message may repeat a URL containing credentials.
        self.exit(1, "FAIL code=INVALID_ARGUMENT request_id=none (see --help)\n")


def positive_seconds(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("positive finite seconds required")
    return number


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8040", help="Local API origin (default: %(default)s)")
    parser.add_argument("--user", default="u_demo", help="Existing API user (default: %(default)s)")
    parser.add_argument("--timeout", type=positive_seconds, default=600.0, help="Deadline per asynchronous job in seconds (default: %(default)s)")
    parser.add_argument("--city", default="上海", help="Recommendation / plan city (default: %(default)s)")
    parser.add_argument("--date", type=date.fromisoformat, help="First day, YYYY-MM-DD (default: current UTC+08 date)")
    parser.add_argument("--output", type=Path, help="New receipt .json under backend/runtime; relative to backend (default: runtime/delivery-acceptance/<run_id>.json)")
    parser.add_argument("--skip-plan", action="store_true", help="Explicitly omit the three-day plan; final status is incomplete, exit 2")
    parser.add_argument("--real-tryon", action="store_true", help="Require a real try-on provider and upload the private synthetic person; may incur charges")
    return parser.parse_args(argv)


def safe_code(value: Any, fallback: str) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", value):
        return value
    return fallback


def resource_id(data: dict[str, Any], field: str) -> str:
    value = data.get(field)
    # IDs in this API are opaque strings. Only safe path components are accepted.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise AcceptanceFailure("INVALID_RESOURCE_ID")
    return value


def string_list(data: dict[str, Any], field: str) -> list[str]:
    values = data.get(field)
    if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
        raise AcceptanceFailure("INVALID_STRING_LIST")
    return values


def normalized_garment_tags(tags: dict[str, Any]) -> dict[str, Any]:
    """Expected confirmation values under recognition.normalize_tags's contract."""
    normalized: dict[str, Any] = {}
    for field in ("category", "color", "pattern", "fit", "warmth"):
        value = tags.get(field)
        if isinstance(value, str):
            value = value.strip()[:MAX_TAG_LENGTH] or None
        normalized[field] = value
    styles: list[str] = []
    for value in string_list(tags, "style_tags"):
        text = value.strip()[:MAX_TAG_LENGTH]
        if text and text not in styles:
            styles.append(text)
        if len(styles) >= MAX_STYLE_TAGS:
            break
    normalized["style_tags"] = styles
    return normalized


def object_list(data: dict[str, Any], field: str) -> list[dict[str, Any]]:
    values = data.get(field)
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise AcceptanceFailure("INVALID_OBJECT_LIST")
    return values


def validate_options(args: argparse.Namespace, run_id: str) -> Path:
    try:
        origin = urlsplit(args.base_url)
        valid = (
            origin.scheme in {"http", "https"}
            and origin.hostname in {"127.0.0.1", "localhost", "::1"}
            and origin.username is None and origin.password is None
            and origin.path in {"", "/"} and not origin.query and not origin.fragment
            and (origin.port is None or 0 < origin.port < 65536)
        )
    except ValueError:
        valid = False
    if not valid:
        raise AcceptanceFailure("INVALID_LOCAL_BASE_URL")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", args.user):
        raise AcceptanceFailure("INVALID_USER")
    if not args.city.strip():
        raise AcceptanceFailure("INVALID_CITY")
    args.base_url = args.base_url.rstrip("/")
    args.date = args.date or datetime.now(timezone(timedelta(hours=8))).date()
    if args.date > date.max - timedelta(days=2):
        raise AcceptanceFailure("INVALID_PLAN_DATE")
    output = args.output or Path("runtime") / "delivery-acceptance" / f"{run_id}.json"
    if not output.is_absolute():
        output = BACKEND / output
    output = output.resolve()
    # This is the runtime directory covered by the repository's .gitignore.
    # Resolve junctions/symlinks too, so an output link cannot escape the directory.
    if RUNTIME.is_symlink() or RUNTIME.resolve() != RUNTIME:
        raise AcceptanceFailure("INVALID_RUNTIME_DIRECTORY")
    if not output.is_relative_to(RUNTIME) or output.suffix.lower() != ".json":
        raise AcceptanceFailure("OUTPUT_MUST_BE_RUNTIME_JSON")
    if output.exists():
        raise AcceptanceFailure("OUTPUT_ALREADY_EXISTS")
    return output


def synthetic_clothing(category: str, prefix: str, image_module: Any, draw_module: Any) -> bytes:
    """Produce a decodable product-style image, with a run-specific visible label."""
    with image_module.new("RGB", (768, 768), "#f3f3f1") as image:
        draw = draw_module.Draw(image)
        outline = "#263244"
        if category == "top":
            draw.polygon([(260, 140), (325, 110), (443, 110), (508, 140), (610, 270), (530, 330), (487, 275), (487, 640), (281, 640), (281, 275), (238, 330), (158, 270)], fill="#e2d6c3", outline=outline, width=5)
            draw.arc((325, 85, 443, 180), 0, 180, fill=outline, width=6)
            draw.line((285, 610, 483, 610), fill=outline, width=3)
        elif category == "bottom":
            draw.polygon([(245, 130), (523, 130), (555, 655), (415, 655), (384, 335), (353, 655), (213, 655)], fill="#344860", outline=outline, width=5)
            draw.line((245, 180, 523, 180), fill="#c6cbd1", width=3)
            draw.line((384, 180, 384, 335), fill="#c6cbd1", width=3)
        else:
            for left, top in ((110, 240), (330, 430)):
                draw.polygon([(left, top), (left + 90, top - 60), (left + 165, top + 30), (left + 285, top + 60), (left + 300, top + 125), (left, top + 125)], fill="#ddddda", outline=outline, width=5)
                draw.line((left + 5, top + 105, left + 293, top + 105), fill=outline, width=6)
                for offset in range(0, 60, 15):
                    draw.line((left + 80 + offset, top + offset // 2, left + 135 + offset, top + 15 + offset // 2), fill=outline, width=4)
        draw.text((24, 725), f"{prefix}-{category}", fill=outline)
        stream = io.BytesIO()
        image.save(stream, format="PNG")
    content = stream.getvalue()
    with image_module.open(io.BytesIO(content)) as decoded:
        decoded.verify()
    return content


def person_bytes(image_module: Any) -> bytes:
    if not PERSON.is_file() or PERSON.stat().st_size > MAX_IMAGE_BYTES:
        raise AcceptanceFailure("SYNTHETIC_PERSON_MISSING_OR_TOO_LARGE")
    try:
        content = PERSON.read_bytes()
        with warnings.catch_warnings():
            warnings.simplefilter("error", image_module.DecompressionBombWarning)
            with image_module.open(io.BytesIO(content), formats=("PNG",)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
                    raise AcceptanceFailure("SYNTHETIC_PERSON_INVALID")
                image.verify()
            # Re-encode to strip metadata from the imported private image.
            with image_module.open(io.BytesIO(content), formats=("PNG",)) as image:
                image.load()
                clean = image.convert("RGB")
                clean.info.clear()
                try:
                    stream = io.BytesIO()
                    clean.save(stream, format="PNG")
                    content = stream.getvalue()
                finally:
                    clean.close()
    except AcceptanceFailure:
        raise
    except Exception:
        raise AcceptanceFailure("SYNTHETIC_PERSON_INVALID") from None
    if not content or len(content) > MAX_IMAGE_BYTES:
        raise AcceptanceFailure("SYNTHETIC_PERSON_INVALID")
    return content


class DeliveryAcceptance:
    def __init__(self, args: argparse.Namespace, client: Any, httpx: Any, output: Path, run_id: str) -> None:
        self.args = args
        self.client = client
        self.httpx = httpx
        self.output = output
        # Reserve six characters for '-avoid', keeping every marker below 40.
        # The receipt retains the full run ID; the marker still has 96 random bits.
        self.prefix = f"delivery-{run_id[:24]}"
        self.request_id = "none"
        self.step = "preflight"
        self.receipt: dict[str, Any] = {
            "schema_version": 1,
            "run_id": run_id,
            "prefix": self.prefix,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "status": "running",
            "user_sha256": hashlib.sha256(args.user.encode("utf-8")).hexdigest(),
            "scope": {"plan_requested": not args.skip_plan, "real_tryon_requested": args.real_tryon},
            "evidence_limits": {
                "profile": "memory_job_result.profile_version; no public full-profile endpoint",
                "worker": "API reports polling backend and HTTP job polling reaches a terminal result; no process identity endpoint",
            },
            "checks": [],
            "jobs": [],
            "mutations": [],
            "created": {"images": [], "garments": []},
            "skipped": ["plan"] if args.skip_plan else [],
        }

    def save(self) -> None:
        # Atomic replacements preserve the last receipt if the process is interrupted.
        temporary = self.output.with_name(f".{self.output.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(self.receipt, stream, ensure_ascii=True, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.output)
        finally:
            temporary.unlink(missing_ok=True)

    def require(self, condition: Any, code: str) -> None:
        if not condition:
            raise AcceptanceFailure(code, self.request_id)

    def passed(self, label: str, **evidence: Any) -> None:
        self.receipt["checks"].append({"check": label, "status": "passed", "request_id": self.request_id, **evidence})
        self.save()
        print(f"OK check={label} request_id={self.request_id}", flush=True)

    def request(self, method: str, path: str, *, expected: int = 200, envelope: bool = True, deadline: float | None = None, **kwargs: Any) -> dict[str, Any]:
        # Generate request IDs locally so receipt fields never copy arbitrary headers.
        self.request_id = f"req_delivery_{uuid.uuid4().hex}"
        headers = {"X-User-Id": self.args.user, "X-Request-Id": self.request_id}
        operation = None
        if method != "GET":
            key = f"{self.prefix}-{uuid.uuid4().hex}"
            headers["Idempotency-Key"] = key
            operation = {"step": self.step, "method": method, "path": path, "idempotency_key": key, "request_id": self.request_id, "status": "submitting"}
            self.receipt["mutations"].append(operation)
            self.save()
        timeout = min(30.0, self.args.timeout)
        if deadline is not None:
            timeout = min(timeout, max(0.001, deadline - time.monotonic()))
        try:
            response = self.client.request(method, path, headers=headers, timeout=timeout, **kwargs)
        except self.httpx.TimeoutException:
            raise AcceptanceFailure("HTTP_TIMEOUT", self.request_id) from None
        except self.httpx.HTTPError:
            raise AcceptanceFailure("HTTP_TRANSPORT_ERROR", self.request_id) from None
        if operation is not None:
            operation.update(status="responded", http_status=response.status_code)
        self.receipt["last_http"] = {"step": self.step, "method": method, "path": path, "http_status": response.status_code, "request_id": self.request_id}
        try:
            body = response.json()
        except (ValueError, UnicodeError):
            raise AcceptanceFailure(f"HTTP_{response.status_code}_NON_JSON", self.request_id) from None
        self.require(isinstance(body, dict), "INVALID_RESPONSE_OBJECT")
        if response.status_code != expected or body.get("error"):
            error = body.get("error")
            code = safe_code(error.get("code") if isinstance(error, dict) else None, f"HTTP_{response.status_code}")
            raise AcceptanceFailure(code, self.request_id)
        self.require(response.headers.get("X-Request-Id") == self.request_id, "REQUEST_ID_HEADER_MISMATCH")
        if not envelope:
            return body
        self.require(body.get("request_id") == self.request_id, "REQUEST_ID_BODY_MISMATCH")
        self.require(isinstance(body.get("data"), dict), "INVALID_RESPONSE_DATA")
        return body["data"]

    def submit(self, path: str, payload: dict[str, Any], job_type: str) -> dict[str, Any]:
        submitted = self.request("POST", path, expected=202, json=payload)
        job_id = resource_id(submitted, "job_id")
        self.require(submitted.get("type") == job_type, "SUBMITTED_JOB_TYPE_MISMATCH")
        return self.wait_job(job_id, job_type)

    def wait_job(self, job_id: str, job_type: str) -> dict[str, Any]:
        evidence: dict[str, Any] = {"job_id": job_id, "type": job_type, "status": "polling", "states": [], "poll_count": 0}
        self.receipt["jobs"].append(evidence)
        self.save()
        started = time.monotonic()
        deadline = started + self.args.timeout
        while time.monotonic() < deadline:
            job = self.request("GET", f"/api/v1/jobs/{job_id}", deadline=deadline)
            self.require(resource_id(job, "job_id") == job_id, "POLLED_JOB_ID_MISMATCH")
            self.require(job.get("type") == job_type, "POLLED_JOB_TYPE_MISMATCH")
            status = job.get("status")
            self.require(status in {"queued", "running", "succeeded", "failed"}, "INVALID_JOB_STATUS")
            evidence.update(status=status, poll_count=evidence["poll_count"] + 1, request_id=self.request_id, elapsed_seconds=round(time.monotonic() - started, 3))
            if not evidence["states"] or evidence["states"][-1] != status:
                evidence["states"].append(status)
                self.save()
            if status == "failed":
                error = job.get("error")
                code = safe_code(error.get("code") if isinstance(error, dict) else None, "JOB_FAILED")
                evidence["error_code"] = code
                raise AcceptanceFailure(code, self.request_id)
            if status == "succeeded":
                self.require(job.get("error") is None and isinstance(job.get("result"), dict), "INVALID_JOB_SUCCESS")
                evidence["warning_count"] = len(object_warnings(job))
                self.save()
                return job["result"]
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(0.75, remaining))
        evidence["status"] = "timed_out"
        raise AcceptanceFailure("JOB_POLL_TIMEOUT", self.request_id)

    def upload(self, content: bytes, label: str) -> dict[str, Any]:
        image = self.request("POST", "/api/v1/images", expected=201, files={"file": (f"{self.prefix}-{label}.png", content, "image/png")})
        image_id = resource_id(image, "image_id")
        self.receipt["created"]["images"].append({"image_id": image_id, "label": label})
        self.save()
        self.require(image.get("media_type") == "image/png", "UPLOADED_MEDIA_TYPE_MISMATCH")
        self.require(image.get("size_bytes") == len(content), "UPLOADED_IMAGE_SIZE_MISMATCH")
        return image

    def verify_tryon_image(self, image_url: str, person: bytes, image_module: Any) -> dict[str, Any]:
        # Follow only the existing API's own media location, with redirects disabled.
        # The media URL and bytes stay in memory and never enter the receipt.
        origin = urlsplit(self.args.base_url)
        try:
            parsed = urlsplit(image_url)
            self.require(not parsed.username and not parsed.password and not parsed.query and not parsed.fragment, "INVALID_TRYON_MEDIA_URL")
            if parsed.netloc:
                self.require((parsed.scheme, parsed.hostname, parsed.port) == (origin.scheme, origin.hostname, origin.port), "TRYON_MEDIA_MUST_BE_LOCAL")
            else:
                self.require(not parsed.scheme and image_url.startswith("/") and not image_url.startswith("//"), "INVALID_TRYON_MEDIA_URL")
            self.require(bool(parsed.path) and "\\" not in parsed.path, "INVALID_TRYON_MEDIA_URL")
        except ValueError:
            raise AcceptanceFailure("INVALID_TRYON_MEDIA_URL", self.request_id) from None
        self.request_id = f"req_delivery_{uuid.uuid4().hex}"
        headers = {"X-User-Id": self.args.user, "X-Request-Id": self.request_id}
        content = bytearray()
        try:
            with self.client.stream("GET", parsed.path, headers=headers, timeout=min(30.0, self.args.timeout)) as response:
                self.receipt["last_http"] = {"step": self.step, "method": "GET", "path": "<tryon-media>", "http_status": response.status_code, "request_id": self.request_id}
                self.require(response.status_code == 200, f"TRYON_IMAGE_HTTP_{response.status_code}")
                self.require(response.headers.get("X-Request-Id") == self.request_id, "REQUEST_ID_HEADER_MISMATCH")
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    self.require(len(content) <= MAX_IMAGE_BYTES, "TRYON_IMAGE_TOO_LARGE")
        except self.httpx.TimeoutException:
            raise AcceptanceFailure("TRYON_IMAGE_HTTP_TIMEOUT", self.request_id) from None
        except self.httpx.HTTPError:
            raise AcceptanceFailure("TRYON_IMAGE_HTTP_ERROR", self.request_id) from None
        self.require(bool(content) and bytes(content) != person, "TRYON_IMAGE_EQUALS_PERSON_OR_EMPTY")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", image_module.DecompressionBombWarning)
                with image_module.open(io.BytesIO(content), formats=("PNG", "JPEG")) as image:
                    self.require(image.width * image.height <= MAX_IMAGE_PIXELS and getattr(image, "n_frames", 1) == 1, "TRYON_IMAGE_INVALID_SIZE")
                    image.verify()
                with image_module.open(io.BytesIO(content), formats=("PNG", "JPEG")) as image:
                    image.load()
                    dimensions = {"width": image.width, "height": image.height}
        except AcceptanceFailure:
            raise
        except Exception:
            raise AcceptanceFailure("TRYON_IMAGE_UNDECODABLE", self.request_id) from None
        return {"size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(), **dimensions}

    def garments(self) -> dict[str, dict[str, Any]]:
        result = self.request("GET", "/api/v1/garments")
        items = object_list(result, "items")
        indexed = {resource_id(item, "garment_id"): item for item in items}
        self.require(len(indexed) == len(items), "DUPLICATE_WARDROBE_ID")
        return indexed

    def check_outfit(self, outfit: dict[str, Any], wardrobe: dict[str, dict[str, Any]]) -> set[str]:
        resource_id(outfit, "outfit_id")
        ids = string_list(outfit, "garment_ids")
        self.require(bool(ids) and len(set(ids)) == len(ids) and set(ids) <= wardrobe.keys(), "OUTFIT_NOT_IN_CONFIRMED_WARDROBE")
        categories = {wardrobe[garment_id].get("tags", {}).get("category") for garment_id in ids}
        # The shared stylist accepts a dress or a top/bottom pair as complete.
        # Its ordinary recommendation mode does not promise an accompanying shoe.
        self.require("dress" in categories or {"top", "bottom"} <= categories, "OUTFIT_INCOMPLETE")
        self.require(isinstance(outfit.get("reason"), str) and bool(outfit["reason"].strip()), "OUTFIT_REASON_MISSING")
        return set(ids)

    def run(self, image_module: Any, draw_module: Any, person: bytes | None) -> None:
        self.step = "health"
        health = self.request("GET", "/healthz", envelope=False)
        self.require(health.get("status") == "ok", "API_UNHEALTHY")
        self.require(health.get("job_backend") == "polling", "POLLING_WORKER_REQUIRED")
        handlers = health.get("handlers", {})
        self.require(isinstance(handlers, dict), "INVALID_HEALTH_HANDLERS")
        for job_type, owner in (("garment_analysis", "liuboyuan"), ("recommendation", "tangruibin"), ("memory_update", "liuboyuan")):
            self.require(handlers.get(job_type) == owner, "REAL_MODULE_HANDLER_REQUIRED")
        capabilities = health.get("capabilities")
        self.require(isinstance(capabilities, dict), "MISSING_CAPABILITIES")
        self.receipt["configuration"] = {
            "job_backend": "polling",
            "recognition_model": capabilities.get("recognition") == "model",
            "recommendation_model": capabilities.get("recommendation") == "model",
            "context_model": capabilities.get("context") == "model",
            "visual_review": capabilities.get("visual_review") is True,
            "live_weather": health.get("weather_fixtures") == "live",
            "real_tryon_provider": capabilities.get("tryon") in {"relay", "fashn"},
        }
        if self.args.real_tryon:
            self.require(capabilities.get("tryon") in {"relay", "fashn"}, "REAL_TRYON_PROVIDER_REQUIRED")
            self.require(handlers.get("tryon") == capabilities["tryon"], "REAL_TRYON_HANDLER_REQUIRED")
        self.passed("health_and_polling_backend")

        self.step = "wardrobe"
        before = self.garments()
        self.receipt["existing_garment_count"] = len(before)
        created: dict[str, dict[str, Any]] = {}
        colors = {"top": "beige", "bottom": "navy", "shoes": "gray"}
        warmth = "light" if health.get("weather_fixtures") == "hot" else "medium"
        self.receipt["configuration"]["synthetic_warmth"] = warmth
        for category in ("top", "bottom", "shoes"):
            content = synthetic_clothing(category, self.prefix, image_module, draw_module)
            image = self.upload(content, category)
            analysis = self.submit("/api/v1/garments:analyze", {"image_id": image["image_id"]}, "garment_analysis")
            self.require(analysis.get("image_id") == image["image_id"] and isinstance(analysis.get("tags"), dict), "INVALID_ANALYSIS_RESULT")
            self.require(analysis["tags"].get("category") in {"top", "bottom", "dress", "shoes", "outerwear"} and bool(analysis["tags"].get("color")), "INVALID_ANALYSIS_TAGS")
            # Confirmation is the user's correction boundary. Give the known synthetic
            # shape its category, using light clothing for the hot weather fixture.
            # Only this newly uploaded image is confirmed.
            tags = {"category": category, "color": colors[category], "pattern": "solid", "fit": "regular", "warmth": warmth, "style_tags": ["minimal", self.prefix]}
            expected_tags = normalized_garment_tags(tags)
            unconfirmed = self.garments()
            self.require(not any(item.get("image_id") == image["image_id"] for item in unconfirmed.values()), "UNCONFIRMED_IMAGE_VISIBLE_IN_WARDROBE")
            garment = self.request("POST", "/api/v1/garments", expected=201, json={"image_id": image["image_id"], "tags": tags})
            garment_id = resource_id(garment, "garment_id")
            self.require(garment_id not in before and garment_id not in created, "NEW_GARMENT_ID_COLLISION")
            self.receipt["created"]["garments"].append({"garment_id": garment_id, "image_id": image["image_id"], "category": category})
            self.save()
            self.require(garment.get("image_id") == image["image_id"] and garment.get("tags") == expected_tags, "GARMENT_CONFIRMATION_MISMATCH")
            created[garment_id] = garment
        wardrobe = self.garments()
        self.require(all(wardrobe.get(key) == item for key, item in before.items()), "EXISTING_WARDROBE_CHANGED")
        self.require(all(wardrobe.get(key) == item for key, item in created.items()), "NEW_WARDROBE_READBACK_MISMATCH")
        self.passed("synthetic_upload_analysis_confirmation", created_count=len(created))

        self.step = "preferences"
        previous = self.request("GET", "/api/v1/preferences")
        liked = string_list(previous, "liked_styles")
        avoided = string_list(previous, "avoid_tags")
        preferences = {"liked_styles": [*liked, self.prefix], "avoid_tags": [*avoided, f"{self.prefix}-avoid"]}
        saved = self.request("PUT", "/api/v1/preferences", json=preferences)
        readback = self.request("GET", "/api/v1/preferences")
        self.require(saved == preferences and readback == preferences, "PREFERENCES_READBACK_MISMATCH")
        self.passed("preferences_merge_and_readback", existing_liked_count=len(liked), existing_avoid_count=len(avoided))

        self.step = "inspiration"
        top = next(item for item in created.values() if item["tags"]["category"] == "top")
        inspiration = self.request("POST", "/api/v1/inspirations", expected=201, json={"image_id": top["image_id"], "tags": [self.prefix], "source_url": None})
        inspiration_id = resource_id(inspiration, "inspiration_id")
        self.receipt["created"]["inspiration_id"] = inspiration_id
        self.save()
        inspirations = self.request("GET", "/api/v1/inspirations")
        match = [item for item in object_list(inspirations, "items") if item.get("inspiration_id") == inspiration_id]
        self.require(len(match) == 1 and match[0] == inspiration and inspiration.get("image_id") == top["image_id"] and inspiration.get("tags") == [self.prefix], "INSPIRATION_READBACK_MISMATCH")
        self.passed("inspiration_saved_and_listed")

        self.step = "recommendation"
        context = {"city": self.args.city, "date": self.args.date.isoformat(), "scene": "commute"}
        payload = {**context, "reference_image_id": top["image_id"], "request": f"{self.prefix} 请从我的已确认衣橱推荐上装、下装和鞋，优先使用带 {self.prefix} 标签的单品。"}
        recommendation = self.submit("/api/v1/recommendations", payload, "recommendation")
        recommendation_id = resource_id(recommendation, "recommendation_id")
        self.receipt["created"]["recommendation_id"] = recommendation_id
        self.save()
        saved_recommendation = self.request("GET", f"/api/v1/recommendations/{recommendation_id}")
        self.require(saved_recommendation == recommendation, "RECOMMENDATION_READBACK_MISMATCH")
        outfits = object_list(saved_recommendation, "outfits")
        self.require(1 <= len(outfits) <= 2, "RECOMMENDATION_OUTFITS_MISSING")
        wardrobe = self.garments()
        outfit_ids = [resource_id(outfit, "outfit_id") for outfit in outfits]
        self.require(len(set(outfit_ids)) == len(outfit_ids), "DUPLICATE_OUTFIT_ID")
        for outfit in outfits:
            self.check_outfit(outfit, wardrobe)
        self.receipt["created"]["outfit_ids"] = outfit_ids
        self.passed("recommendation_saved_and_confirmed_items", outfit_count=len(outfits), warning_count=len(object_warnings(recommendation)))

        self.step = "feedback_memory"
        versions: list[int] = []
        for sequence in (1, 2):
            feedback = self.request("POST", "/api/v1/feedback", expected=201, json={"outfit_id": outfit_ids[0], "action": "like", "reason": f"{self.prefix}-memory-{sequence}"})
            feedback_id = resource_id(feedback, "feedback_id")
            job_id = resource_id(feedback, "memory_job_id")
            self.receipt["created"].setdefault("feedback", []).append({"feedback_id": feedback_id, "memory_job_id": job_id})
            self.save()
            result = self.wait_job(job_id, "memory_update")
            version = result.get("profile_version")
            self.require(type(version) is int and version > 0, "INVALID_MEMORY_PROFILE_VERSION")
            if versions:
                self.require(version > versions[-1], "MEMORY_PROFILE_VERSION_NOT_ADVANCED")
            versions.append(version)
            self.receipt["profile_versions"] = versions.copy()
            self.save()
        self.require(len({item["feedback_id"] for item in self.receipt["created"]["feedback"]}) == 2, "FEEDBACK_REUSED_HISTORY")
        self.require(len({item["memory_job_id"] for item in self.receipt["created"]["feedback"]}) == 2, "MEMORY_JOB_REUSED_HISTORY")
        self.passed("feedback_memory_newer_profile_version", previous_version=versions[0], profile_version=versions[1])

        self.step = "plan"
        if self.args.skip_plan:
            print("INCOMPLETE check=three_day_plan code=EXPLICITLY_SKIPPED request_id=none", flush=True)
        else:
            days = [{"date": (self.args.date + timedelta(days=index)).isoformat(), "scene": scene} for index, scene in enumerate(("commute", "casual", "business"))]
            max_items = 5
            plan = self.submit("/api/v1/plans", {"city": self.args.city, "days": days, "max_items": max_items}, "plan")
            plan_id = resource_id(plan, "plan_id")
            self.receipt["created"]["plan_id"] = plan_id
            self.save()
            planned = object_list(plan, "days")
            self.require([day.get("date") for day in planned] == [day["date"] for day in days], "PLAN_DATES_MISMATCH")
            packing = string_list(plan, "packing_garment_ids")
            self.require(bool(packing) and len(set(packing)) == len(packing) and len(packing) <= max_items, "PLAN_PACKING_LIMIT_FAILED")
            wardrobe = self.garments()
            used: set[str] = set()
            for day in planned:
                self.require(isinstance(day.get("outfit"), dict), "PLAN_OUTFIT_MISSING")
                used.update(self.check_outfit(day["outfit"], wardrobe))
            self.require(used == set(packing), "PLAN_PACKING_UNION_MISMATCH")
            self.passed("three_day_plan", day_count=len(planned), packing_count=len(packing), max_items=max_items)

        self.step = "routing"
        routed = self.request("POST", "/api/v1/assistant/route", json={"text": "帮我推荐一套通勤穿搭", "context": context})
        self.require(routed.get("action") == "recommend" and routed.get("missing_fields") == [] and routed.get("question") is None, "RECOMMEND_ROUTE_FAILED")
        arguments = routed.get("arguments")
        self.require(isinstance(arguments, dict) and all(arguments.get(key) == value for key, value in context.items()), "ROUTE_ARGUMENTS_MISMATCH")
        self.passed("assistant_recommend_route")

        self.step = "real_tryon"
        if self.args.real_tryon:
            self.require(person is not None, "SYNTHETIC_PERSON_MISSING")
            candidates = [(outfit, garment_id) for outfit in outfits for garment_id in outfit["garment_ids"] if wardrobe[garment_id].get("tags", {}).get("category") == "top"]
            self.require(bool(candidates), "SAVED_RECOMMENDATION_TOP_REQUIRED")
            # Prefer this run's top when it really appears in a saved recommendation.
            candidates.sort(key=lambda pair: pair[1] not in created)
            outfit, garment_id = candidates[0]
            person_image = self.upload(person, "synthetic-person")
            result = self.submit("/api/v1/tryons", {"person_image_id": person_image["image_id"], "outfit_id": outfit["outfit_id"], "garment_id": garment_id}, "tryon")
            tryon_id = resource_id(result, "tryon_id")
            result_image_id = resource_id(result, "image_id")
            self.require(result_image_id not in {person_image["image_id"], wardrobe[garment_id]["image_id"]}, "TRYON_RETURNED_INPUT_IMAGE")
            self.require(isinstance(result.get("image_url"), str) and bool(result["image_url"]), "TRYON_RESULT_IMAGE_MISSING")
            self.receipt["created"]["tryon"] = {"tryon_id": tryon_id, "image_id": result_image_id, "outfit_id": outfit["outfit_id"], "garment_id": garment_id}
            self.save()
            image_evidence = self.verify_tryon_image(result["image_url"], person, image_module)
            self.passed("real_tryon_saved_result", image=image_evidence)

        self.step = "final_readback"
        final = self.garments()
        self.require(all(final.get(key) == item for key, item in before.items()), "EXISTING_WARDROBE_CHANGED")
        self.require(all(final.get(key) == item for key, item in created.items()), "NEW_WARDROBE_CHANGED")
        self.passed("existing_and_created_wardrobe_preserved")


def object_warnings(data: dict[str, Any]) -> list[str]:
    # Warning text may include provider details. Only its count reaches the receipt.
    values = data.get("warnings", [])
    if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
        raise AcceptanceFailure("INVALID_WARNING_LIST")
    return values


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.disable(logging.CRITICAL)
    run_id = uuid.uuid4().hex
    acceptance: DeliveryAcceptance | None = None
    receipt_reserved = False
    try:
        output = validate_options(args, run_id)
        try:
            import httpx
            from PIL import Image, ImageDraw
        except ImportError:
            raise AcceptanceFailure("HTTPX_AND_PILLOW_REQUIRED") from None
        person = person_bytes(Image) if args.real_tryon else None
        output.parent.mkdir(parents=True, exist_ok=True)
        # Reserve a fresh path, including against concurrent invocations.
        with output.open("x", encoding="utf-8"):
            pass
        receipt_reserved = True
        with httpx.Client(base_url=args.base_url, trust_env=False, follow_redirects=False) as client:
            acceptance = DeliveryAcceptance(args, client, httpx, output, run_id)
            acceptance.save()
            print(f"RUN run_id={run_id} status=running", flush=True)
            acceptance.run(Image, ImageDraw, person)
            status = "incomplete" if args.skip_plan else "passed"
            acceptance.receipt.update(status=status, finished_at=datetime.now(timezone.utc).isoformat())
            acceptance.save()
            print(f"{status.upper()} run_id={run_id} receipt={output.relative_to(BACKEND).as_posix()}", flush=True)
            return 2 if args.skip_plan else 0
    except (Exception, KeyboardInterrupt) as exc:
        request_id = acceptance.request_id if acceptance is not None else "none"
        code = "INTERRUPTED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_EXECUTION_ERROR"
        if isinstance(exc, AcceptanceFailure):
            code = exc.code
            if exc.request_id != "none":
                request_id = exc.request_id
        print(f"FAIL code={code} request_id={request_id}", file=sys.stderr, flush=True)
        if acceptance is not None:
            acceptance.receipt.update(status="failed", finished_at=datetime.now(timezone.utc).isoformat(), failure={"step": acceptance.step, "code": code, "request_id": request_id})
            try:
                acceptance.save()
                print(f"RECEIPT path={acceptance.output.relative_to(BACKEND).as_posix()}", file=sys.stderr)
            except Exception:
                print(f"FAIL code=RECEIPT_WRITE_FAILED request_id={request_id}", file=sys.stderr)
        elif receipt_reserved:
            # Keep the reserved runtime file identifiable if client setup failed.
            try:
                output.write_text(json.dumps({"run_id": run_id, "status": "failed", "failure": {"code": code, "request_id": request_id}}) + "\n", encoding="utf-8")
            except Exception:
                print(f"FAIL code=RECEIPT_WRITE_FAILED request_id={request_id}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
