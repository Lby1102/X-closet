"""图片上传（02 · ``POST /images``）。

覆盖：201 + 可访问的 image_url、JPEG/PNG、401、413、422、跨用户 404、存储路径隔离。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import ImageRow

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from app.guozijun.images import (
    MAX_IMAGE_BYTES,
    ImageTooLarge,
    ensure_within_limit,
    new_image_id,
)


class UploadTests(unittest.TestCase):
    def test_jpeg_returns_201_and_env_shape(self):
        with support.app_client() as (client, _app):
            response = support.upload(client)
            self.assertEqual(response.status_code, 201, response.text)
            body = response.json()
            self.assertEqual(set(body), {"data", "request_id"})
            self.assertTrue(body["request_id"].startswith("req_"))
            data = body["data"]
            self.assertTrue(data["image_id"].startswith("img_"))
            self.assertTrue(data["image_url"].startswith("/media/"))
            self.assertEqual(data["media_type"], "image/jpeg")

    def test_uploaded_bytes_are_served_back(self):
        with support.app_client() as (client, _app):
            image = support.upload(client).json()["data"]
            served = client.get(image["image_url"])
            self.assertEqual(served.status_code, 200)
            self.assertEqual(served.content, support.JPEG)

    def test_png_accepted(self):
        with support.app_client() as (client, _app):
            response = support.upload(client, support.PNG, name="a.png")
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()["data"]["media_type"], "image/png")

    def test_missing_user_header_is_401(self):
        with support.app_client() as (client, _app):
            response = client.post(
                "/api/v1/images", files={"file": ("a.jpg", support.JPEG, "image/jpeg")}
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["error"]["code"], "UNAUTHORIZED")

    def test_unknown_user_is_401(self):
        with support.app_client() as (client, _app):
            response = support.upload(client, user="intruder")
            self.assertEqual(response.status_code, 401)

    def test_non_image_is_422(self):
        with support.app_client() as (client, _app):
            response = support.upload(client, b"%PDF-1.7 not an image")
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["error"]["code"], "INVALID_IMAGE")
            self.assertFalse(response.json()["error"]["retryable"])

    def test_empty_file_is_422(self):
        with support.app_client() as (client, _app):
            response = support.upload(client, b"")
            self.assertEqual(response.status_code, 422)

    def test_content_type_header_is_not_trusted(self):
        """声明 image/jpeg 但内容是 PDF，必须按文件头判成 422。"""
        with support.app_client() as (client, _app):
            response = client.post(
                "/api/v1/images",
                headers=support.headers(),
                files={"file": ("fake.jpg", b"%PDF-1.7", "image/jpeg")},
            )
            self.assertEqual(response.status_code, 422)

    def test_超过_10mb_是_413(self):
        with support.app_client() as (client, _app):
            big = b"\xff\xd8\xff" + b"0" * (MAX_IMAGE_BYTES + 10)
            response = support.upload(client, big, name="big.jpg")
            self.assertEqual(response.status_code, 413, response.text)
            self.assertEqual(response.json()["error"]["code"], "IMAGE_TOO_LARGE")

    def test_other_users_image_is_404(self):
        with support.app_client() as (client, _app):
            image_id = support.upload_id(client, user=support.OTHER)
            response = client.post(
                "/api/v1/garments",
                headers=support.headers(support.USER),
                json={
                    "image_id": image_id,
                    "tags": {"category": "top", "color": "white"},
                },
            )
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json()["error"]["code"], "IMAGE_NOT_FOUND")

    def test_media_path_is_user_scoped(self):
        with support.app_client() as (client, _app):
            image = support.upload(client).json()["data"]
            self.assertIn(f"/{support.USER}/", image["image_url"])

    def test_image_id_is_unique_across_uploads(self):
        self.assertNotEqual(new_image_id(), new_image_id())


class DecodingAndPersistenceTests(unittest.TestCase):
    def assert_no_image_saved(self, app):
        services = app.state.services
        with services.db.session() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(ImageRow)), 0)
        root = app.state.settings.resolved_media_root
        self.assertEqual([p for p in root.rglob("*") if p.is_file()], [])

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertEqual(body["error"]["code"], code)
        self.assertTrue(body["request_id"])
        self.assertEqual(body["request_id"], response.headers.get("X-Request-Id"))

    def test_forged_truncated_and_unsupported_images_leave_no_file_or_row(self):
        corrupted_png = bytearray(support.PNG)
        corrupted_png[29] ^= 1  # IHDR CRC 不再匹配
        invalid = {
            "fake.jpg": b"\xff\xd8\xffnot-a-jpeg",
            "fake.png": b"\x89PNG\r\n\x1a\nnot-a-png",
            "truncated.jpg": support.JPEG[:-2],
            "truncated.png": support.PNG[:40],
            "corrupt.png": bytes(corrupted_png),
            "unsupported.gif": support.image_bytes("GIF"),
        }
        with support.app_client() as (client, app):
            for name, payload in invalid.items():
                with self.subTest(name=name):
                    self.assert_error(support.upload(client, payload, name=name), 422, "INVALID_IMAGE")
                    self.assert_no_image_saved(app)

    def test_invalid_pixels_with_valid_png_checksum_are_rejected(self):
        import struct
        import zlib

        payload = bytearray(support.PNG)
        offset = payload.index(b"IDAT")
        length = struct.unpack(">I", payload[offset - 4:offset])[0]
        payload[offset + 4:offset + 4 + length] = b"x" * length
        payload[offset + 4 + length:offset + 8 + length] = struct.pack(">I", zlib.crc32(payload[offset:offset + 4 + length]))
        with support.app_client() as (client, app):
            self.assert_error(support.upload(client, bytes(payload)), 422, "INVALID_IMAGE")
            self.assert_no_image_saved(app)

    def test_decoded_type_overrides_misleading_filename_and_mime(self):
        with support.app_client() as (client, _):
            response = client.post(
                "/api/v1/images", headers=support.headers(),
                files={"file": ("incorrect.jpg", support.PNG, "text/plain")},
            )
            self.assertEqual(response.status_code, 201, response.text)
            image = response.json()["data"]
            self.assertEqual(image["media_type"], "image/png")
            served = client.get(image["image_url"])
            self.assertEqual(served.headers["content-type"], "image/png")
            self.assertEqual(served.content, support.PNG)

    def test_byte_limit_is_inclusive(self):
        with support.app_client(max_image_bytes=len(support.PNG)) as (client, _):
            self.assertEqual(support.upload(client, support.PNG).status_code, 201)
            self.assert_error(support.upload(client, support.PNG + b"x"), 413, "IMAGE_TOO_LARGE")

    def test_large_decoded_image_is_rejected_before_storage(self):
        with support.app_client(max_image_pixels=1024) as (client, app):
            self.assert_error(support.upload(client, support.image_bytes("PNG", (33, 33))), 422, "INVALID_IMAGE")
            self.assert_no_image_saved(app)

    def test_corrupt_later_png_frame_is_also_rejected(self):
        from io import BytesIO
        from PIL import Image

        stream = BytesIO()
        with Image.new("RGB", (8, 8), "red") as first, Image.new("RGB", (8, 8), "blue") as second:
            first.save(stream, format="PNG", save_all=True, append_images=[second], duration=100)
        payload = stream.getvalue()
        with support.app_client() as (client, _):
            self.assertEqual(support.upload(client, payload).status_code, 201)
        with support.app_client() as (client, app):
            self.assert_error(support.upload(client, payload[:payload.index(b"fdAT") + 8]), 422, "INVALID_IMAGE")
            self.assert_no_image_saved(app)

    def test_multipage_pixel_budget_is_cumulative(self):
        from io import BytesIO
        from PIL import Image

        stream = BytesIO()
        with Image.new("RGB", (8, 8), "red") as first, Image.new("RGB", (8, 8), "blue") as second:
            first.save(stream, format="PNG", save_all=True, append_images=[second], duration=100)
        with support.app_client(max_image_pixels=100) as (client, app):
            self.assert_error(support.upload(client, stream.getvalue()), 422, "INVALID_IMAGE")
            self.assert_no_image_saved(app)

    def test_write_failure_cleans_partial_file_and_returns_request_id(self):
        with support.app_client() as (_, app):
            with TestClient(app, raise_server_exceptions=False) as client:
                with patch("app.guozijun.storage.os.replace", side_effect=OSError("test disk failure")):
                    self.assert_error(support.upload(client), 500, "TASK_FAILED")
                self.assert_no_image_saved(app)

    def test_sql_failure_cleans_saved_file_and_returns_request_id(self):
        with support.app_client() as (_, app):
            with TestClient(app, raise_server_exceptions=False) as client:
                with patch.object(Session, "commit", side_effect=RuntimeError("test SQL commit failure")):
                    self.assert_error(support.upload(client), 500, "TASK_FAILED")
                self.assert_no_image_saved(app)

    def test_url_failure_also_cleans_saved_file(self):
        with support.app_client() as (_, app):
            with TestClient(app, raise_server_exceptions=False) as client:
                with patch.object(app.state.services.images.storage, "url_for", side_effect=ValueError("test URL failure")):
                    self.assert_error(support.upload(client), 500, "TASK_FAILED")
                self.assert_no_image_saved(app)


class EarlyLimitTests(unittest.TestCase):
    """超出上限要在**读进内存之前**就拒绝（UploadFile.size 先挡一道）。"""

    def test_declared_size_over_limit_raises_413(self):
        with self.assertRaises(ImageTooLarge):
            ensure_within_limit(MAX_IMAGE_BYTES + 1, MAX_IMAGE_BYTES)

    def test_declared_size_unknown_is_allowed(self):
        ensure_within_limit(None, MAX_IMAGE_BYTES)

    def test_declared_size_within_limit_is_allowed(self):
        ensure_within_limit(1024, MAX_IMAGE_BYTES)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
