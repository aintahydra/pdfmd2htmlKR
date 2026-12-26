"""DeepL batch translation backend."""

from __future__ import annotations

import asyncio
from typing import Any

import deepl

from pdf2html.config import Settings
from pdf2html.models.translation import (
    ProviderStatus,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)
from pdf2html.services.translator.base import (
    BaseTranslator,
    ProviderUnavailableError,
    RetriableTranslationError,
    TranslationError,
    retry_with_backoff,
)


def _normalize_deepl_target(target_lang: str) -> str:
    code = (target_lang or "ko").strip().upper()
    if code == "EN":
        return "EN-US"
    return code


def _normalize_deepl_source(source_lang: str) -> str | None:
    if not source_lang or source_lang.strip().lower() == "auto":
        return None
    return source_lang.strip().upper().split("-")[0]


class DeepLTranslator(BaseTranslator):
    """DeepL batch translator using the official deepl Python SDK."""

    provider_id = "deepl"
    display_name = "DeepL"
    requires_api_key = True
    supports_context = False

    def __init__(
        self,
        settings: Settings,
        *,
        client: Any | None = None,
        retry_base_delay: float = 0.5,
    ) -> None:
        self.settings = settings
        self._client = client
        self._retry_base_delay = retry_base_delay

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        key = self.settings.deepl_api_key.strip()
        if not key:
            raise ProviderUnavailableError(
                "DEEPL_API_KEY is not configured. Add it to .env to use DeepL."
            )
        self._client = deepl.Translator(key)
        return self._client

    async def probe(self) -> ProviderStatus:
        if not self.settings.deepl_api_key.strip() and self._client is None:
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message="Set DEEPL_API_KEY in .env to enable DeepL.",
                models=["default"],
                default_model="default",
            )

        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=self.requires_api_key,
            supports_context=self.supports_context,
            available=True,
            status_message="Ready",
            models=["default"],
            default_model="default",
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

        client = self._get_client()
        texts = [item.text for item in items]
        src = _normalize_deepl_source(source_lang)
        tgt = _normalize_deepl_target(target_lang or self.settings.target_language)

        def _sync_translate() -> Any:
            kwargs: dict[str, Any] = {"target_lang": tgt}
            if src is not None:
                kwargs["source_lang"] = src
            return client.translate_text(texts, **kwargs)

        async def _op() -> TranslationResult:
            try:
                raw_results = await asyncio.to_thread(_sync_translate)
            except deepl.AuthorizationException as exc:
                raise ProviderUnavailableError(
                    "DeepL authentication failed. Check DEEPL_API_KEY."
                ) from exc
            except deepl.QuotaExceededException as exc:
                raise ProviderUnavailableError(
                    "DeepL quota exceeded for the configured API key."
                ) from exc
            except (deepl.TooManyRequestsException, deepl.ConnectionException) as exc:
                raise RetriableTranslationError(
                    f"Transient DeepL API error: {exc}"
                ) from exc
            except Exception as exc:
                status = getattr(exc, "http_status_code", None)
                if status in (401, 403):
                    raise ProviderUnavailableError(
                        "DeepL authentication failed. Check DEEPL_API_KEY."
                    ) from exc
                if status in (429, 500, 502, 503, 504):
                    raise RetriableTranslationError(
                        f"Transient DeepL API error: {exc}"
                    ) from exc
                raise TranslationError(f"DeepL API error: {exc}") from exc

            if not isinstance(raw_results, list):
                raw_results = [raw_results]

            translations: dict[str, str] = {}
            for item, res in zip(items, raw_results, strict=False):
                text_val = getattr(res, "text", str(res))
                translations[item.id] = str(text_val).strip()

            return TranslationResult(translations=translations)

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )
