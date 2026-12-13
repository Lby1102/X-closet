"""Optional local CLIP image embeddings; explicit CLIP failures never become hashes."""
from __future__ import annotations

import asyncio
import io
import math
import threading
from functools import lru_cache
from typing import TYPE_CHECKING

from .wardrobe import HashImageEmbedder, ImageEmbedder

if TYPE_CHECKING:
    from app.core.config import Settings

CLIP_MODEL = "openai/clip-vit-base-patch32"
# Pin weights and preprocessing so API/Worker vectors remain in the same space.
CLIP_REVISION = "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268"
_LOAD_LOCK = threading.Lock()


class EmbeddingUnavailable(RuntimeError):
    """Configured local embedding cannot be produced."""


class _Runtime:
    def __init__(self, model: str, device: str):
        import torch
        from transformers import CLIPImageProcessor, CLIPModel, CLIPTokenizerFast

        self.torch = torch
        self.lock = threading.Lock()
        self.processor = CLIPImageProcessor.from_pretrained(model, revision=CLIP_REVISION)
        self.encoder = CLIPModel.from_pretrained(model, revision=CLIP_REVISION).to(device).eval()
        self.tokenizer = None
        self.tokenizer_class = CLIPTokenizerFast


@lru_cache(maxsize=2)
def _load_runtime(model: str, device: str) -> _Runtime:
    return _Runtime(model, device)


def _runtime(model: str, device: str) -> _Runtime:
    # lru_cache alone can execute a cold factory more than once concurrently.
    with _LOAD_LOCK:
        return _load_runtime(model, device)


class LocalClipEmbedder:
    dimension = 512

    def __init__(self, *, model: str = CLIP_MODEL, device: str = "cpu"):
        if model != CLIP_MODEL or device not in {"cpu", "cuda"}:
            raise ValueError("Unsupported local CLIP configuration")
        self._model = model
        self.device = device
        self.model = f"clip:{model}@{CLIP_REVISION}"

    def _embed(self, content: bytes) -> list[float]:
        try:
            from PIL import Image, ImageOps

            runtime = _runtime(self._model, self.device)
            # Bound execution per process; model load and CPU work stay off event loop.
            with runtime.lock, Image.open(io.BytesIO(content)) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                try:
                    inputs = runtime.processor(images=image, return_tensors="pt")
                    inputs = {key: value.to(self.device) for key, value in inputs.items()}
                    with runtime.torch.inference_mode():
                        vector = runtime.encoder.get_image_features(**inputs)
                        values = vector.detach().float().cpu().reshape(-1).tolist()
                finally:
                    image.close()
            if len(values) != self.dimension or not all(math.isfinite(v) for v in values):
                raise ValueError("Invalid embedding")
            norm = math.sqrt(sum(value * value for value in values))
            if not math.isfinite(norm) or norm <= 0:
                raise ValueError("Zero embedding")
            return [value / norm for value in values]
        except Exception:
            # Do not expose local paths, provider messages, or image bytes.
            raise EmbeddingUnavailable("本地图像 Embedding 不可用，请检查依赖及模型缓存") from None

    async def embed_image(self, image, content: bytes) -> list[float]:
        return await asyncio.to_thread(self._embed, bytes(content))


def build_embedder(settings: Settings) -> ImageEmbedder:
    if settings.embedding_provider == "hash":
        return HashImageEmbedder()
    return LocalClipEmbedder(model=settings.embedding_model, device=settings.embedding_device)
