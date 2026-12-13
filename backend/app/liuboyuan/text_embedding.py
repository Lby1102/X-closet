"""Text embeddings share the pinned local CLIP model with clothing images."""

from __future__ import annotations

import asyncio
import math

from app.liuboyuan.embedding_api import (
    CLIP_MODEL,
    CLIP_REVISION,
    EmbeddingUnavailable,
    _runtime,
)


class LocalClipTextEmbedder:
    """Encode trend text in the same pinned CLIP space as local image vectors."""

    dimension = 512

    def __init__(self, device: str = "cpu", *, model: str = CLIP_MODEL) -> None:
        if model != CLIP_MODEL or device not in {"cpu", "cuda"}:
            raise ValueError("Unsupported local CLIP configuration")
        self._model = model
        self.device = device
        self.model = f"clip-text:{model}@{CLIP_REVISION}"

    def _embed(self, text: str) -> list[float]:
        try:
            content = str(text).strip()
            if not content:
                raise ValueError("Text must not be empty")

            runtime = _runtime(self._model, self.device)
            with runtime.lock:
                if runtime.tokenizer is None:
                    runtime.tokenizer = runtime.tokenizer_class.from_pretrained(
                        self._model,
                        revision=CLIP_REVISION,
                    )
                inputs = runtime.tokenizer(
                    content,
                    return_tensors="pt",
                    truncation=True,
                    max_length=77,
                )
                inputs = {key: value.to(self.device) for key, value in inputs.items()}
                with runtime.torch.inference_mode():
                    values = (
                        runtime.encoder.get_text_features(**inputs)
                        .detach()
                        .float()
                        .cpu()
                        .reshape(-1)
                        .tolist()
                    )

            norm = math.sqrt(sum(value * value for value in values))
            if (
                len(values) != self.dimension
                or not math.isfinite(norm)
                or norm <= 0
                or not all(math.isfinite(value) for value in values)
            ):
                raise ValueError("Invalid text vector")
            return [value / norm for value in values]
        except Exception:
            raise EmbeddingUnavailable(
                "本地文本向量不可用，请检查模型与分词器缓存"
            ) from None

    async def embed_text(self, text: str) -> list[float]:
        return await asyncio.to_thread(self._embed, text)
