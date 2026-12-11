"""图片上传（02 · ``POST /images``）。

覆盖：201 + 可访问的 image_url、JPEG/PNG、401、413、422、跨用户 404、存储路径隔离。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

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
