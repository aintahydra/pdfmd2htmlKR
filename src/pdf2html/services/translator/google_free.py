"""Zero-config Google Translate backend powered by deep-translator."""

from __future__ import annotations

import asyncio
from typing import Any

from deep_translator import GoogleTranslator

from pdf2html.config import Settings
from pdf2html.models.translation import (
    ProviderStatus,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)
from pdf2html.services.translator.base import (
    BaseTranslator,
    RetriableTranslationError,
    TranslationError,
    retry_with_backoff,
)

# Unique sentinel unlikely to be altered by Google Translate
_SENTINEL = "\n[[[PDF2HTML_SEP_9F8E7D]]]\n"
_SENTINEL_MARKER = "[[[PDF2HTML_SEP_9F8E7D]]]"


class GoogleFreeTranslator(BaseTranslator):
    """Free Google Translate backend via deep-translator (zero API key required)."""

    provider_id = "google"
    display_name = "Google Translate (Free)"
    requires_api_key = False
    supports_context = False

    def __init__(
        self,
        settings: Settings,
        *,
        max_concurrency: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        self.settings = settings
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._retry_base_delay = retry_base_delay

    async def probe(self) -> ProviderStatus:
        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=self.requires_api_key,
            supports_context=self.supports_context,
            available=True,
            status_message="Ready (no API key required)",
            models=["default"],
            default_model="default",
        )

    def _translate_sync(self, text: str, source_lang: str, target_lang: str) -> str:
        translator = GoogleTranslator(source=source_lang, target=target_lang)
        translated = translator.translate(text)
        return translated if isinstance(translated, str) else text

    async def _translate_one_with_retry(
        self, text: str, source_lang: str, target_lang: str
    ) -> str:
        async def _op() -> str:
            try:
                async with self._semaphore:
                    return await asyncio.to_thread(
                        self._translate_sync, text, source_lang, target_lang
                    )
            except Exception as exc:
                raise RetriableTranslationError(
                    f"Google Translate request failed: {exc}"
                ) from exc

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )

    async def translate_batch(
        self,
        items: list[TranslationItem],
        model: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ko",
        context: TranslationContext | None = None,
    ) -> TranslationResult:
        if not items:
            return TranslationResult()

        src = source_lang or "auto"
        tgt = target_lang or self.settings.target_language or "ko"

        if len(items) == 1:
            translated = await self._translate_one_with_retry(items[0].text, src, tgt)
            return TranslationResult(translations={items[0].id: translated.strip()})

        # Attempt sentinel-batched translation to minimize HTTP round-trips
        combined = _SENTINEL.join(item.text for item in items)
        try:
            combined_out = await self._translate_one_with_retry(combined, src, tgt)
            parts = [p.strip() for p in combined_out.split(_SENTINEL_MARKER)]
            if len(parts) == len(items) and all(parts):
                return TranslationResult(
                    translations={
                        item.id: part for item, part in zip(items, parts, strict=True)
                    }
                )
        except TranslationError:
            # Fall through to per-item translation below
            pass

        # Fallback: translate each item individually so ID alignment is guaranteed
        translations: dict[str, str] = {}
        for item in items:
            translated = await self._translate_one_with_retry(item.text, src, tgt)
            translations[item.id] = translated.strip()

        return TranslationResult(translations=translations)
