"""Exercise upload/media through a running API; never starts or changes its configuration.

Run against an isolated test database/user. Writes JSON receipts and generated non-personal
JPEG/PNG fixtures to --out, and creates images plus one analysis Job through the API.
The optional --worker-probe runs the assembled image reader in a separate process,
using the caller's existing XCLOSET_* settings (no credentials are recorded).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import httpx
from PIL import Image, ImageDraw


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8012")
    parser.add_argument("--frontend-url", default="")
    parser.add_argument("--user", default="u_demo")
    parser.add_argument("--other-user", default="u_upload_other")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-probe", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for name in ("receipt.json", "sample.png", "sample.jpg"):
        if (args.out / name).exists():
            parser.error(f"Evidence already exists: {args.out / name}; choose a new --out")
    with Image.new("RGB", (768, 768), "#f0ece5") as image:
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((32, 32, 736, 736), radius=24, fill="#fffdf8")
        draw.polygon([(286, 184), (208, 208), (130, 326), (224, 378), (266, 316), (266, 570), (502, 570), (502, 316), (544, 378), (638, 326), (560, 208), (482, 184)], fill="#335f96")
        draw.arc((324, 142, 444, 242), 0, 180, fill="#fffdf8", width=14)
        draw.text((218, 652), "X-CLOSET / SYNTHETIC UPLOAD FIXTURE", fill="#21334c")
        image.save(args.out / "sample.png")
        image.save(args.out / "sample.jpg", quality=92)
    png = (args.out / "sample.png").read_bytes()
    jpeg = (args.out / "sample.jpg").read_bytes()
    cases = []
    receipt = {
        "recorded_at": datetime.now().astimezone().isoformat(),
        "base_url": args.base_url,
        "frontend_url": args.frontend_url or None,
        "scope": "local HTTP / generated garment drawing / isolated test user; not a real-photo recognition or PostgreSQL review rerun",
        "cases": cases,
    }

    def record(label, response, request):
        item = {"case": label, "request": request, "status": response.status_code,
                "request_id_header": response.headers.get("x-request-id")}
        if "application/json" in response.headers.get("content-type", ""):
            item["response"] = response.json()
        else:
            item["response"] = {"content_type": response.headers.get("content-type"),
                                "size_bytes": len(response.content), "sha256": digest(response.content)}
        cases.append(item)
        write_json(args.out / "receipt.json", receipt)
        return item

    def upload(label, data, filename, mime, status, code=None, user=args.user):
        headers = {"X-User-Id": user} if user else {}
        response = client.post("/api/v1/images", headers=headers, files={"file": (filename, data, mime)})
        record(label, response, {"method": "POST", "path": "/api/v1/images", "headers": headers,
                                "multipart": {"field": "file", "filename": filename, "content_type": mime,
                                              "size_bytes": len(data), "sha256": digest(data)}})
        assert response.status_code == status, (label, response.text)
        assert response.json()["request_id"] == response.headers["x-request-id"]
        if code:
            assert response.json()["error"]["code"] == code, (label, response.text)
        return response

    with httpx.Client(base_url=args.base_url, timeout=15) as client:
        response = client.get("/healthz")
        record("health", response, {"method": "GET", "path": "/healthz"})
        response.raise_for_status()
        png_response = upload("png_success", png, "sample.png", "image/png", 201)
        image = png_response.json()["data"]
        jpeg_response = upload("jpeg_success", jpeg, "sample.jpg", "image/jpeg", 201)
        for label, ref, original in [("png_media", image, png), ("jpeg_media", jpeg_response.json()["data"], jpeg)]:
            response = client.get(ref["image_url"])
            record(label, response, {"method": "GET", "url": str(response.request.url)})
            assert response.status_code == 200 and response.content == original
        receipt["primary_image"] = {**image, "accessible_url": urljoin(args.base_url, image["image_url"]),
                                    "sha256": digest(png), "request_id": png_response.json()["request_id"]}
        upload("forged_png", b"\x89PNG\r\n\x1a\nfake-content", "fake.png", "image/png", 422, "INVALID_IMAGE")
        upload("truncated_jpeg", jpeg[:-20], "truncated.jpg", "image/jpeg", 422, "INVALID_IMAGE")
        upload("wrong_format", b"%PDF-1.7", "fake.jpg", "image/jpeg", 422, "INVALID_IMAGE")
        upload("empty", b"", "empty.png", "image/png", 422, "INVALID_IMAGE")
        upload("too_large", png + b"0" * (10485761 - len(png)), "over-10mib.png", "image/png", 413, "IMAGE_TOO_LARGE")
        upload("missing_user", png, "sample.png", "image/png", 401, "UNAUTHORIZED", user="")
        headers = {"X-User-Id": args.other_user, "Idempotency-Key": "upload-media-cross-user"}
        response = client.post("/api/v1/garments:analyze", headers=headers, json={"image_id": image["image_id"]})
        record("cross_user_business_denied", response, {"method": "POST", "path": "/api/v1/garments:analyze", "headers": headers, "json": {"image_id": image["image_id"]}})
        assert response.status_code == 404 and response.json()["error"]["code"] == "IMAGE_NOT_FOUND"
        headers = {"X-User-Id": args.user, "Idempotency-Key": "upload-media-analysis-" + image["image_id"]}
        response = client.post("/api/v1/garments:analyze", headers=headers, json={"image_id": image["image_id"]})
        record("analysis_submit", response, {"method": "POST", "path": "/api/v1/garments:analyze", "headers": headers, "json": {"image_id": image["image_id"]}})
        assert response.status_code == 202, response.text
        job_id = response.json()["data"]["job_id"]
        deadline = time.monotonic() + 20
        while True:
            response = client.get(f"/api/v1/jobs/{job_id}", headers={"X-User-Id": args.user})
            record("analysis_poll", response, {"method": "GET", "path": f"/api/v1/jobs/{job_id}", "headers": {"X-User-Id": args.user}})
            job = response.json()["data"]
            if job["status"] in ("failed", "succeeded") or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        assert job["status"] == "succeeded" and job["result"]["image_id"] == image["image_id"], job
        response = client.get("/api/v1/garments", headers={"X-User-Id": args.user})
        record("no_implicit_confirmation", response, {"method": "GET", "path": "/api/v1/garments", "headers": {"X-User-Id": args.user}})
        assert all(row["image_id"] != image["image_id"] for row in response.json()["data"]["items"])
        if args.frontend_url:
            with httpx.Client(base_url=args.frontend_url, timeout=15) as frontend:
                response = frontend.get(image["image_url"])
                record("frontend_media_proxy", response, {"method": "GET", "url": str(response.request.url)})
                assert response.status_code == 200 and response.content == png
                receipt["primary_image"]["frontend_accessible_url"] = urljoin(args.frontend_url, image["image_url"])
        if args.worker_probe:
            import subprocess
            command = [sys.executable, str(Path(__file__).with_name("verify_image_worker_read.py")), "--user", args.user, "--image-id", image["image_id"]]
            process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=20)
            (args.out / "worker-probe.log").write_text(process.stderr, encoding="utf-8")
            assert process.returncode == 0, process.stderr
            probe = json.loads(process.stdout)
            assert probe["sha256"] == digest(png), probe
            receipt["worker_storage_probe"] = probe
        receipt["result"] = "passed"
        write_json(args.out / "receipt.json", receipt)
        print(json.dumps(receipt["primary_image"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
