"""Provider discovery, concurrent async probing, and translator factory."""

from __future__ import annotations

import asyncio

from pdf2html.config import Settings
from pdf2html.models.translation import ProviderStatus
from pdf2html.services.translator.anthropic_claude import AnthropicTranslator
from pdf2html.services.translator.base import BaseTranslator, ProviderUnavailableError
from pdf2html.services.translator.deepl import DeepLTranslator
from pdf2html.services.translator.gemini import GeminiTranslator
from pdf2html.services.translator.google_free import GoogleFreeTranslator
from pdf2html.services.translator.ollama import OllamaTranslator
from pdf2html.services.translator.openai_compat import OpenAICompatTranslator


class TranslatorRegistry:
    """Manages pluggable translation providers, concurrent probes, and model resolution."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._providers: dict[str, BaseTranslator] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        defaults: list[BaseTranslator] = [
            OllamaTranslator(self.settings),
            GoogleFreeTranslator(self.settings),
            GeminiTranslator(self.settings),
            OpenAICompatTranslator(self.settings),
            AnthropicTranslator(self.settings),
            DeepLTranslator(self.settings),
        ]
        for provider in defaults:
            self._providers[provider.provider_id] = provider

    def register(self, translator: BaseTranslator) -> None:
        """Register or replace a translation provider instance."""
        self._providers[translator.provider_id] = translator

    def list_provider_ids(self) -> list[str]:
        return list(self._providers.keys())

    def get(self, provider_id: str) -> BaseTranslator:
        key = (provider_id or self.settings.default_provider).strip().lower()
        translator = self._providers.get(key)
        if translator is None:
            known = ", ".join(self._providers.keys())
            raise ProviderUnavailableError(
                f"Unknown translation provider '{provider_id}'. Available: {known}"
            )
        return translator

    def default_model_for(self, provider_id: str) -> str:
        key = (provider_id or self.settings.default_provider).strip().lower()
        if key == "ollama":
            return self.settings.ollama_model.strip() or "qwen2.5:7b"
        if key == "gemini":
            return self.settings.gemini_model.strip() or "gemini-2.5-flash"
        if key == "openai":
            return self.settings.openai_model.strip() or "gpt-4o-mini"
        if key == "anthropic":
            return self.settings.anthropic_model.strip() or "claude-sonnet-4-5"
        return "default"

    def resolve_model(self, provider_id: str, model: str | None = None) -> str:
        if model and model.strip():
            return model.strip()
        return self.default_model_for(provider_id)

    async def probe_all(self) -> list[ProviderStatus]:
        """Probe all registered providers concurrently without letting one failure block others."""
        providers = list(self._providers.values())

        async def _safe_probe(provider: BaseTranslator) -> ProviderStatus:
            try:
                return await provider.probe()
            except Exception as exc:
                return ProviderStatus(
                    provider_id=provider.provider_id,
                    display_name=provider.display_name,
                    requires_api_key=provider.requires_api_key,
                    supports_context=provider.supports_context,
                    available=False,
                    status_message=f"Probe failed: {exc}",
                    models=[],
                    default_model=self.default_model_for(provider.provider_id),
                )

        return list(await asyncio.gather(*(_safe_probe(p) for p in providers)))
