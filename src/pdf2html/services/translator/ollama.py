"""Local Ollama translation backend configured via config.toml and httpx."""

from __future__ import annotations

from typing import Any

import httpx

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

PROBE_TIMEOUT_SECONDS = 2.0


class OllamaTranslator(BaseTranslator):
    """Offline local LLM translator backed by Ollama HTTP API (/api/tags & /api/chat)."""

    provider_id = "ollama"
    display_name = "Ollama (Local)"
    requires_api_key = False
    supports_context = True

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_base_delay: float = 0.5,
    ) -> None:
        self.settings = settings
        self._transport = transport
        self._retry_base_delay = retry_base_delay

    @property
    def base_url(self) -> str:
        return self.settings.ollama_base_url.rstrip("/")

    def _make_client(self, timeout: float) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": timeout,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    def _pick_default_model(self, discovered: list[str]) -> str:
        configured = self.settings.ollama_model.strip()
        if configured in discovered:
            return configured
        # Handle tagless match (e.g. "qwen2.5:7b" vs "qwen2.5:latest")
        for m in discovered:
            if configured and m.split(":")[0] == configured.split(":")[0]:
                return m
        return discovered[0] if discovered else configured

    async def probe(self) -> ProviderStatus:
        configured_model = self.settings.ollama_model.strip() or "qwen2.5:7b"
        try:
            async with self._make_client(timeout=PROBE_TIMEOUT_SECONDS) as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
                payload = resp.json()
        except Exception:
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message=f"Ollama is offline or unreachable at {self.base_url}.",
                models=[],
                default_model=configured_model,
            )

        raw_models = payload.get("models") if isinstance(payload, dict) else []
        models: list[str] = []
        if isinstance(raw_models, list):
            for entry in raw_models:
                if isinstance(entry, dict):
                    name = str(entry.get("name") or entry.get("model") or "").strip()
                    if name and name not in models:
                        models.append(name)

        if not models:
            return ProviderStatus(
                provider_id=self.provider_id,
                display_name=self.display_name,
                requires_api_key=self.requires_api_key,
                supports_context=self.supports_context,
                available=False,
                status_message=(
                    f"Ollama is running at {self.base_url}, but no models are installed. "
                    f"Run `ollama pull {configured_model}`."
                ),
                models=[],
                default_model=configured_model,
            )

        default_model = self._pick_default_model(models)
        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=self.requires_api_key,
            supports_context=self.supports_context,
            available=True,
            status_message=f"Ready ({len(models)} local model(s) at {self.base_url})",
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

        chosen_model = (model or self.settings.ollama_model or "qwen2.5:7b").strip()
        system_prompt, user_prompt = build_llm_prompts(
            items,
            source_lang=source_lang,
            target_lang=target_lang or self.settings.target_language,
            context=context,
            context_mode=self.settings.context_mode,
        )

        body = {
            "model": chosen_model,
            "stream": False,
            "format": "json",
            "options": {
                "num_ctx": self.settings.ollama_num_ctx,
                "temperature": 0.2,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        async def _op() -> TranslationResult:
            try:
                async with self._make_client(
                    timeout=float(self.settings.ollama_timeout_seconds)
                ) as client:
                    resp = await client.post("/api/chat", json=body)
            except httpx.ConnectError as exc:
                raise ProviderUnavailableError(
                    f"Cannot connect to Ollama at {self.base_url}. Is Ollama running?"
                ) from exc
            except httpx.TimeoutException as exc:
                raise RetriableTranslationError(
                    f"Ollama timed out after {self.settings.ollama_timeout_seconds}s."
                ) from exc
            except httpx.HTTPError as exc:
                raise RetriableTranslationError(
                    f"Ollama HTTP transport error: {exc}"
                ) from exc

            if resp.status_code == 404:
                raise ProviderUnavailableError(
                    f"Ollama model '{chosen_model}' not found at {self.base_url}. "
                    f"Run `ollama pull {chosen_model}`."
                )
            if resp.status_code in (429, 500, 502, 503, 504):
                raise RetriableTranslationError(
                    f"Ollama server error (HTTP {resp.status_code}): {resp.text[:200]}"
                )
            if resp.status_code >= 400:
                raise TranslationError(
                    f"Ollama request rejected (HTTP {resp.status_code}): {resp.text[:200]}"
                )

            try:
                data = resp.json()
            except ValueError as exc:
                raise RetriableTranslationError(
                    f"Ollama returned non-JSON HTTP response: {resp.text[:200]}"
                ) from exc

            message = data.get("message") if isinstance(data, dict) else None
            raw_content = (
                message.get("content", "") if isinstance(message, dict) else ""
            )
            return parse_llm_json_response(str(raw_content), items)

        return await retry_with_backoff(
            _op, max_attempts=3, base_delay=self._retry_base_delay
        )
