"""Google Gemini translation backend using the google-genai SDK."""

from __future__ import annotations

from typing import Any

from google import genai
from google.genai import types as genai_types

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
    build_llm_prompts,
    parse_llm_json_response,
    retry_with_backoff,
)

_DEFAULT_GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
]


def _is_auth_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (401, 403):
        return True
    msg = str(exc).lower()
    return "api key" in msg or "permission_denied" in msg or "unauthenticated" in msg


def _is_retriable_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (408, 429, 500, 502, 503, 504):
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("429", "rate limit", "resource_exhausted", "unavailable", "timeout", "503", "500")
    )


class GeminiTranslator(BaseTranslator):
    """Structured JSON Korean translator powered by Google Gemini."""

    provider_id = "gemini"
    display_name = "Google Gemini"
    requires_api_key = True
    supports_context = True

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
        if not self.settings.gemini_api_key.strip():
            raise ProviderUnavailableError(
                "GEMINI_API_KEY is not configured. Add it to .env to use Gemini."
            )
        self._client = genai.Client(api_key=self.settings.gemini_api_key.strip())
        return self._client

    def _available_models(self) -> list[str]:
        configured = self.settings.gemini_model.strip() or "gemini-2.5-flash"
        models = [configured]
        for m in _DEFAULT_GEMINI_MODELS:
            if m not in models:
                models.append(m)
        return models

    async def probe(self) -> ProviderStatus:
        models = self._available_models()
        default_model = models[0]
        if not self.settings.gemini_api_key.strip() and self._client is None:
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message="Set GEMINI_API_KEY in .env to enable Gemini.",
                models=models,
                default_model=default_model,
            )

        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=self.requires_api_key,
            supports_context=self.supports_context,
            available=True,
            status_message="Ready",
            models=models,
            default_model=default_model,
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
        chosen_model = (model or self.settings.gemini_model or "gemini-2.5-flash").strip()
        system_prompt, user_prompt = build_llm_prompts(
            items,
            source_lang=source_lang,
            target_lang=target_lang or self.settings.target_language,
            context=context,
            context_mode=self.settings.context_mode,
        )

        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            temperature=0.2,
        )

        async def _op() -> TranslationResult:
            try:
                response = await client.aio.models.generate_content(
                    model=chosen_model,
                    contents=user_prompt,
                    config=config,
                )
            except Exception as exc:
                if _is_auth_error(exc):
                    raise ProviderUnavailableError(
                        "Gemini authentication failed. Check GEMINI_API_KEY."
                    ) from exc
                if _is_retriable_error(exc):
                    raise RetriableTranslationError(
                        f"Transient Gemini API error: {exc}"
                    ) from exc
                raise TranslationError(f"Gemini API error: {exc}") from exc

            raw_text = getattr(response, "text", None) or ""
            return parse_llm_json_response(raw_text, items)

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )
