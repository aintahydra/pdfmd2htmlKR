"""OpenAI and OpenAI-compatible API translation backend."""

from __future__ import annotations

from typing import Any

import openai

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

_DEFAULT_OPENAI_MODELS = [
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-4.1-mini",
]


class OpenAICompatTranslator(BaseTranslator):
    """Structured JSON translator for OpenAI and OpenAI-compatible endpoints."""

    provider_id = "openai"
    display_name = "OpenAI / Compatible"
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

    def _has_credentials(self) -> bool:
        return bool(
            self._client is not None
            or self.settings.openai_api_key.strip()
            or self.settings.openai_base_url.strip()
        )

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = self.settings.openai_api_key.strip()
        base_url = self.settings.openai_base_url.strip() or None
        if not api_key and not base_url:
            raise ProviderUnavailableError(
                "OPENAI_API_KEY is not configured. Add it to .env (or set OPENAI_BASE_URL)."
            )
        self._client = openai.AsyncOpenAI(
            api_key=api_key or "not-needed",
            base_url=base_url,
        )
        return self._client

    def _available_models(self) -> list[str]:
        configured = self.settings.openai_model.strip() or "gpt-4o-mini"
        models = [configured]
        for m in _DEFAULT_OPENAI_MODELS:
            if m not in models:
                models.append(m)
        return models

    async def probe(self) -> ProviderStatus:
        models = self._available_models()
        default_model = models[0]
        if not self._has_credentials():
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message="Set OPENAI_API_KEY in .env to enable OpenAI.",
                models=models,
                default_model=default_model,
            )

        base_url = self.settings.openai_base_url.strip()
        status_msg = f"Ready ({base_url})" if base_url else "Ready"
        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=self.requires_api_key,
            supports_context=self.supports_context,
            available=True,
            status_message=status_msg,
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
        chosen_model = (model or self.settings.openai_model or "gpt-4o-mini").strip()
        system_prompt, user_prompt = build_llm_prompts(
            items,
            source_lang=source_lang,
            target_lang=target_lang or self.settings.target_language,
            context=context,
            context_mode=self.settings.context_mode,
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        async def _call(use_json_mode: bool) -> Any:
            kwargs: dict[str, Any] = {
                "model": chosen_model,
                "messages": messages,
                "temperature": 0.2,
            }
            if use_json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            return await client.chat.completions.create(**kwargs)

        async def _op() -> TranslationResult:
            try:
                try:
                    response = await _call(use_json_mode=True)
                except openai.BadRequestError as bad_req:
                    # Some OpenAI-compatible servers reject response_format=json_object
                    if "response_format" in str(bad_req).lower():
                        response = await _call(use_json_mode=False)
                    else:
                        raise
            except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
                raise ProviderUnavailableError(
                    "OpenAI authentication failed. Check OPENAI_API_KEY."
                ) from exc
            except (
                openai.RateLimitError,
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
            ) as exc:
                raise RetriableTranslationError(
                    f"Transient OpenAI API error: {exc}"
                ) from exc
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code in (401, 403):
                    raise ProviderUnavailableError(
                        "OpenAI authentication failed. Check OPENAI_API_KEY."
                    ) from exc
                if status_code in (408, 429, 500, 502, 503, 504):
                    raise RetriableTranslationError(
                        f"Transient OpenAI API error: {exc}"
                    ) from exc
                raise TranslationError(f"OpenAI API error: {exc}") from exc

            raw_text = ""
            choices = getattr(response, "choices", None) or []
            if choices:
                msg = getattr(choices[0], "message", None)
                raw_text = getattr(msg, "content", None) or ""
            return parse_llm_json_response(raw_text, items)

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )
