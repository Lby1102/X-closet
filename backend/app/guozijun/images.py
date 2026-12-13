"""图片上传（02 · ``POST /images``）。

规则（全部来自 02）：
    * ``multipart/form-data``，字段名 ``file``；
    * 照片为 JPEG 或 PNG，单张上限 10 MB；
    * 超限 413 ``IMAGE_TOO_LARGE``，无法解码 422 ``INVALID_IMAGE``；
    * 按用户隔离，别人的 ``image_id`` 一律 404（不泄露资源是否存在）；
    * 图片落对象存储，数据库保存 ``image_id / 所属用户 / 存储位置``。

**接入点（给刘博远）**：本类同时满足他 ``app/liuboyuan/images.py`` 里的 ``ImageStore``
协议 —— ``add`` / ``get`` / ``content`` 三个方法签名一致，因此

    from app.guozijun.images import ImageService
    services = build_services(image_store=my_image_service)

就能把他那套 Mock 存储直接换成真实存储，业务代码一行不用改。
"""

from __future__ import annotations

import logging
import struct
import uuid
import warnings
import zlib
from io import BytesIO

from PIL import Image as PillowImage
from anyio import CapacityLimiter, to_thread

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import ImageNotFound, ImageTooLarge, InvalidImage
from app.core.time import now_utc_naive
from app.db.models import ImageRow
from app.guozijun.storage import LocalDiskStorage, Storage
from app.shared.models import Image

__all__ = [
    "JPEG_MAGIC",
    "MAX_IMAGE_BYTES",
    "PNG_MAGIC",
    "ImageService",
    "detect_media_type",
    "ensure_within_limit",
    "new_image_id",
    "validate_image",
]

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_ALLOWED = {"image/jpeg": "jpg", "image/png": "png"}


def detect_media_type(data: bytes) -> str | None:
    """按文件头判断格式。

    02 允许 JPEG / PNG；这里**不看** 请求里的 Content-Type —— 客户端声明的类型
    不可信（刘博远 ``images.py`` 的注释也是同一结论）。
    """
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(PNG_MAGIC):
        return "image/png"
    return None


def validate_image(data: bytes, max_pixels: int) -> str:
    """验证容器和实际像素数据；不信任扩展名或客户端 Content-Type。"""
    media_type = detect_media_type(data)
    if media_type is None:
        raise InvalidImage("图片无法解码：仅支持 JPEG 或 PNG")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", PillowImage.DecompressionBombWarning)
            # verify 检查结构/校验和，load 才会完整解码；两者需分别打开图片。
            with PillowImage.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
                frames = getattr(image, "n_frames", 1)
                if image.width * image.height * frames > max_pixels:
                    raise InvalidImage(f"图片解码像素总数超过 {max_pixels}，请缩小图片后重试")
                image.verify()
            with PillowImage.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
                for frame in range(getattr(image, "n_frames", 1)):
                    image.seek(frame)
                    image.load()
    except (PillowImage.DecompressionBombError, PillowImage.DecompressionBombWarning) as exc:
        raise InvalidImage("图片尺寸过大，无法安全解码，请缩小图片后重试") from exc
    except (OSError, SyntaxError, ValueError, EOFError, struct.error, zlib.error) as exc:
        raise InvalidImage("图片无法完整解码：文件已损坏或内容不完整，请重新选择 JPEG/PNG") from exc
    return media_type


def new_image_id() -> str:
    """``img_`` + 12 位十六进制：跨用户唯一，符合 02 的 string ID。"""
    return f"img_{uuid.uuid4().hex[:12]}"


def ensure_within_limit(size: int | None, max_bytes: int = MAX_IMAGE_BYTES) -> None:
    """按**声明长度**提前拒绝超大文件，避免把 10 MB 以上读进内存再说 413。

    ``UploadFile.size`` 在 Starlette 里由 multipart 解析器给出；拿不到（``None``）时
    留给 :meth:`ImageService.add` 按实际字节数校验。
    """
    if isinstance(size, int) and size > max_bytes:
        raise ImageTooLarge(
            f"单张图片上限 {max_bytes // (1024 * 1024)} MB，本次 {size} 字节"
        )


class ImageService:
    """上传、按用户读取、取原始内容。

    方法声明为 ``async`` 是为了对齐刘博远模块的调用方式；内部的数据库与磁盘操作都是
    短事务，课程规模下不需要再套线程池。
    """

    def __init__(
        self,
        db: Database,
        storage: Storage,
        settings: Settings,
        *,
        max_bytes: int | None = None,
    ) -> None:
        self.db = db
        self.storage = storage
        self.settings = settings
        self.max_bytes = int(max_bytes or settings.max_image_bytes)
        self._decode_limiter = CapacityLimiter(settings.image_decode_concurrency)

    # ---- 写 -------------------------------------------------------------- #
    async def add(
        self, user_id: str, data: bytes, *, content_type: str | None = None
    ) -> Image:
        """校验并保存一张图片，返回 02 的 ``Image``。"""
        payload = bytes(data or b"")
        if not payload:
            raise InvalidImage("图片内容为空，无法解码")
        if len(payload) > self.max_bytes:
            raise ImageTooLarge(
                f"单张图片上限 {self.max_bytes // (1024 * 1024)} MB，"
                f"本次 {len(payload)} 字节"
            )
        media_type = await to_thread.run_sync(
            validate_image, payload, self.settings.max_image_pixels,
            limiter=self._decode_limiter,
        )

        image_id = new_image_id()
        storage_key = self.storage.save(
            user_id=user_id, image_id=image_id, data=payload, media_type=media_type
        )
        try:
            image_url = self.storage.url_for(storage_key)
            with self.db.session() as session:
                session.add(
                    ImageRow(
                        image_id=image_id,
                        user_id=user_id,
                        storage_key=storage_key,
                        image_url=image_url,
                        media_type=media_type,
                        size_bytes=len(payload),
                        created_at=now_utc_naive(),
                    )
                )
        except Exception:
            # 元数据没落库就删掉已写入的对象，避免留下孤儿文件
            try:
                self.storage.delete(storage_key)
            except Exception:  # pragma: no cover - 清理失败不掩盖原始错误
                logger.warning("回滚图片对象失败 storage_key=%s", storage_key)
            raise

        logger.info("图片已保存 user=%s image=%s size=%s", user_id, image_id, len(payload))
        return Image(
            image_id=image_id,
            image_url=image_url,
            media_type=media_type,
            size_bytes=len(payload),
        )

    # ---- 读 -------------------------------------------------------------- #
    async def get(self, user_id: str, image_id: str) -> Image:
        """按用户读取元数据；不属于该用户时 404。"""
        with self.db.session() as session:
            row = self._find(session, user_id, image_id)
            return self._to_model(row)

    async def content(self, user_id: str, image_id: str) -> bytes:
        """取原图字节（识别、以图搜衣、试穿都要用）。"""
        with self.db.session() as session:
            row = self._find(session, user_id, image_id)
            storage_key = row.storage_key
        try:
            return self.storage.read(storage_key)
        except FileNotFoundError as exc:  # 元数据在、对象没了
            raise ImageNotFound(f"图片对象已丢失：{image_id}") from exc

    async def delete(self, user_id: str, image_id: str) -> None:
        with self.db.session() as session:
            row = self._find(session, user_id, image_id)
            storage_key = row.storage_key
            session.delete(row)
        self.storage.delete(storage_key)

    # ---- 内部 ------------------------------------------------------------ #
    @staticmethod
    def _find(session: Session, user_id: str, image_id: str) -> ImageRow:
        row = session.scalar(
            select(ImageRow).where(
                ImageRow.image_id == str(image_id), ImageRow.user_id == str(user_id)
            )
        )
        if row is None:
            # 他人的图片同样 404，不泄露资源是否存在（02）
            raise ImageNotFound(f"图片不存在：{image_id}")
        return row

    @staticmethod
    def _to_model(row: ImageRow) -> Image:
        return Image(
            image_id=row.image_id,
            image_url=row.image_url,
            media_type=row.media_type,
            size_bytes=row.size_bytes,
        )


def build_image_service(db: Database, settings: Settings) -> ImageService:
    """按配置装配（本地磁盘实现）。"""
    storage = LocalDiskStorage(settings.resolved_media_root, settings.media_url_prefix)
    return ImageService(db, storage, settings)
