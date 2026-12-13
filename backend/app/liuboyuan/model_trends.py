"""Text-model adapter for the existing trends ``ModelStyleExtractor`` port."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Awaitable, Callable

from app.integration.model_gateway import ModelGateway, ModelGatewayError, ModelGatewayParseError
from app.liuboyuan.trends import ExtractedTrend, FetchedPage, ModelStyleExtractor as _ModelStyleExtractor

__all__ = ["ModelStyleExtractor", "build_model_style_extractor"]


class ModelStyleExtractor:
    """Keep the established ``extract(FetchedPage)`` contract and sanitize failures."""

    def __init__(
        self,
        gateway_or_callback: ModelGateway | Callable[[str], Awaitable[str]],
        *,
        max_items: int = 3,
        page_chars: int = 4000,
        allow_external_urls: bool = False,
    ) -> None:
        self.gateway = gateway_or_callback
        self.allow_external_urls = allow_external_urls
        self._max_items = max(1, max_items)
        self._extractor = _ModelStyleExtractor(
            self._complete_json,
            max_items=self._max_items,
            page_chars=page_chars,
        )

    async def _complete_json(self, prompt: str) -> str:
        try:
            if callable(self.gateway):
                return await self.gateway(prompt)
            return await self.gateway.complete_json(prompt)
        except ModelGatewayError:
            raise
        except Exception:
            raise ModelGatewayError("趋势风格抽取失败", code="MODEL_PROVIDER_FAILED") from None

    async def extract(self, page: FetchedPage) -> list[ExtractedTrend]:
        # Keep source page text, but replace remote image URLs with opaque local
        # candidate tokens. The existing extractor requires image_url candidates
        # and uses them to guard hallucinated outputs. Restore URLs only after it
        # returns, without asking the model provider to fetch them.
        if self.allow_external_urls:
            safe_page = page
            token_to_url: dict[str, str] = {}
        else:
            candidate_urls = list(page.image_urls)[: self._max_items]
            token_to_url = {
                f"candidate-image-{index + 1}": url
                for index, url in enumerate(candidate_urls)
            }
            safe_page = replace(page, image_urls=tuple(token_to_url))
        try:
            cases = await self._extractor.extract(safe_page)
            if self.allow_external_urls:
                return cases
            return [
                case.model_copy(update={"image_url": token_to_url[case.image_url]})
                for case in cases
                if case.image_url in token_to_url
            ]
        except ModelGatewayError:
            raise
        except Exception:
            raise ModelGatewayParseError("模型趋势结果不可用") from None


def build_model_style_extractor(
    settings: Any,
    *,
    gateway: ModelGateway | None = None,
    transport: Any = None,
    max_items: int = 3,
    page_chars: int = 4000,
    allow_external_urls: bool = False,
) -> ModelStyleExtractor:
    """Construct the text trend extractor from ``Settings.text_*``."""
    active = gateway or ModelGateway.from_settings(settings, "text", transport=transport)
    return ModelStyleExtractor(
        active,
        max_items=max_items,
        page_chars=page_chars,
        allow_external_urls=allow_external_urls,
    )
