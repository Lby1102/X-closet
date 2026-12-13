"""对象存储的本地实现。

02 只要求 ``image_url`` 可访问（示例值就是 ``/media/img_1.jpg``），所以课程演示用
「本地磁盘 + 静态挂载」即可，不引入 MinIO / S3。

真实切换点：把 :class:`Storage` 换成一个 S3/OSS 实现（``save`` 返回 object key，
``image_url`` 由 CDN 拼接），``ImageService`` 不用改。
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Protocol

__all__ = ["LocalDiskStorage", "Storage", "safe_segment"]

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_segment(value: str, *, fallback: str = "unknown") -> str:
    """把 user_id / 文件名压成安全的路径片段，防止目录穿越。"""
    text = _SAFE.sub("_", str(value or "")).strip("._")
    return text or fallback


class Storage(Protocol):
    """存储端口：``save`` 返回存储键，``read`` 按存储键取回内容。"""

    def save(
        self, *, user_id: str, image_id: str, data: bytes, media_type: str
    ) -> str: ...

    def read(self, storage_key: str) -> bytes: ...

    def delete(self, storage_key: str) -> None: ...

    def url_for(self, storage_key: str) -> str: ...


class LocalDiskStorage:
    """``media_root/<user>/<image_id>.<ext>``，对外地址 ``<url_prefix>/<user>/<image_id>.<ext>``。"""

    _EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}

    def __init__(self, root: Path | str, url_prefix: str = "/media") -> None:
        self.root = Path(root).expanduser().resolve()
        self.url_prefix = "/" + url_prefix.strip("/")
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- 写 -------------------------------------------------------------- #
    def save(
        self, *, user_id: str, image_id: str, data: bytes, media_type: str
    ) -> str:
        ext = self._EXTENSIONS.get(media_type, "bin")
        key = f"{safe_segment(user_id)}/{safe_segment(image_id)}.{ext}"
        path = self._resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 完整写入后才替换目标，写盘失败不会留半张可访问的图片。
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return key

    # ---- 读 -------------------------------------------------------------- #
    def read(self, storage_key: str) -> bytes:
        path = self._resolve(storage_key)
        if not path.is_file():
            raise FileNotFoundError(f"存储对象不存在：{storage_key}")
        return path.read_bytes()

    def delete(self, storage_key: str) -> None:
        path = self._resolve(storage_key)
        path.unlink(missing_ok=True)

    # ---- 对外地址 -------------------------------------------------------- #
    def url_for(self, storage_key: str) -> str:
        return f"{self.url_prefix}/{storage_key}"

    # ---- 内部 ------------------------------------------------------------ #
    def _resolve(self, storage_key: str) -> Path:
        """把存储键解析成绝对路径，并强制落在 media_root 之内。"""
        candidate = (self.root / storage_key).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError(f"非法的存储键：{storage_key}")
        return candidate
