"""LocalClipEmbedder unit tests with model isolation."""
import math
from unittest.mock import MagicMock, patch

import pytest


class TestLocalClipEmbedder:
    @patch("app.liuboyuan.embedding_api._load_runtime")
    def test_embed_image_calls_model_in_thread(self, mock_load):
        from app.liuboyuan.embedding_api import LocalClipEmbedder

        mock_runtime = MagicMock()
        mock_model = MagicMock()
        mock_vector = MagicMock()
        mock_vector.detach.return_value.float.return_value.cpu.return_value.reshape.return_value.tolist.return_value = (
            [0.6] * 512
        )
        mock_model.get_image_features.return_value = mock_vector
        mock_runtime.encoder = mock_model
        mock_runtime.processor = MagicMock()
        mock_runtime.lock = MagicMock()
        mock_runtime.torch.inference_mode.return_value.__enter__ = MagicMock()
        mock_runtime.torch.inference_mode.return_value.__exit__ = MagicMock()
        mock_load.return_value = mock_runtime

        embedder = LocalClipEmbedder(device="cpu")
        # Synthetic 1×1 PNG
        png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c6300010000050001e9a08c980000000049454e44ae426082")
        
        import asyncio
        result = asyncio.run(embedder.embed_image(None, png))
        
        assert len(result) == 512
        assert all(isinstance(v, float) for v in result)
        assert all(math.isfinite(v) for v in result)
        norm = math.sqrt(sum(v * v for v in result))
        assert math.isclose(norm, 1.0, abs_tol=1e-6)

    def test_raises_on_invalid_device(self):
        from app.liuboyuan.embedding_api import LocalClipEmbedder

        with pytest.raises(ValueError, match="Unsupported"):
            LocalClipEmbedder(device="mps")

    def test_raises_on_invalid_model(self):
        from app.liuboyuan.embedding_api import LocalClipEmbedder

        with pytest.raises(ValueError, match="Unsupported"):
            LocalClipEmbedder(model="other/model")

    @patch("app.liuboyuan.embedding_api._load_runtime")
    def test_embedding_failure_raises_unavailable(self, mock_load):
        from app.liuboyuan.embedding_api import EmbeddingUnavailable, LocalClipEmbedder

        mock_load.side_effect = RuntimeError("Model not found")
        embedder = LocalClipEmbedder()
        
        import asyncio
        with pytest.raises(EmbeddingUnavailable, match="本地图像 Embedding"):
            asyncio.run(embedder.embed_image(None, b"bad"))

    def test_dimension_matches_contract(self):
        from app.liuboyuan.embedding_api import LocalClipEmbedder

        embedder = LocalClipEmbedder()
        assert embedder.dimension == 512
        assert embedder.model.startswith("clip:")
