"""Anthropic Claude translation backend using the official anthropic SDK."""

from __future__ import annotations

from typing import Any

import anthropic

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

_DEFAULT_ANTHROPIC_MODELS = [
    "claude-sonnet-4-5",
    "claude-haiku-4-5",
    "claude-opus-4-5",
    "claude-3-5-sonnet-latest",
]


class AnthropicTranslator(BaseTranslator):
    """Structured JSON Korean translator powered by Anthropic Claude."""

    provider_id = "anthropic"
    display_name = "Anthropic Claude"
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
        key = self.settings.anthropic_api_key.strip()
        if not key:
            raise ProviderUnavailableError(
                "ANTHROPIC_API_KEY is not configured. Add it to .env to use Anthropic Claude."
            )
        self._client = anthropic.AsyncAnthropic(api_key=key)
        return self._client

    def _available_models(self) -> list[str]:
        configured = self.settings.anthropic_model.strip() or "claude-sonnet-4-5"
        models = [configured]
        for m in _DEFAULT_ANTHROPIC_MODELS:
            if m not in models:
                models.append(m)
        return models

    async def probe(self) -> ProviderStatus:
        models = self._available_models()
        default_model = models[0]
        if not self.settings.anthropic_api_key.strip() and self._client is None:
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message="Set ANTHROPIC_API_KEY in .env to enable Anthropic Claude.",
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
        chosen_model = (
            model or self.settings.anthropic_model or "claude-sonnet-4-5"
        ).strip()
        system_prompt, user_prompt = build_llm_prompts(
            items,
            source_lang=source_lang,
            target_lang=target_lang or self.settings.target_language,
            context=context,
            context_mode=self.settings.context_mode,
        )

        async def _op() -> TranslationResult:
            try:
                response = await client.messages.create(
                    model=chosen_model,
                    max_tokens=4096,
                    temperature=0.2,
                    system=system_prompt,
                    messages=[{"role": "user", "content": user_prompt}],
                )
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
                raise ProviderUnavailableError(
                    "Anthropic authentication failed. Check ANTHROPIC_API_KEY."
                ) from exc
            except (
                anthropic.RateLimitError,
                anthropic.APITimeoutError,
                anthropic.APIConnectionError,
                anthropic.InternalServerError,
            ) as exc:
                raise RetriableTranslationError(
                    f"Transient Anthropic API error: {exc}"
                ) from exc
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code in (401, 403):
                    raise ProviderUnavailableError(
                        "Anthropic authentication failed. Check ANTHROPIC_API_KEY."
                    ) from exc
                if status_code in (408, 429, 500, 502, 503, 504, 529):
                    raise RetriableTranslationError(
                        f"Transient Anthropic API error: {exc}"
                    ) from exc
                raise TranslationError(f"Anthropic API error: {exc}") from exc

            content_blocks = getattr(response, "content", None) or []
            text_parts: list[str] = []
            for block in content_blocks:
                block_text = getattr(block, "text", None)
                if isinstance(block_text, str):
                    text_parts.append(block_text)
            raw_text = "\n".join(text_parts)
            return parse_llm_json_response(raw_text, items)

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )
