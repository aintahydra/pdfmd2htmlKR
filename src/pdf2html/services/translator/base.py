"""Abstract translator interface, step-by-step chunker, retry helper, and LLM prompt/JSON utils."""

from __future__ import annotations

import asyncio
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import TypeVar

from pdf2html.models.translation import (
    ProviderStatus,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)
from pdf2html.services.text_utils import (
    is_mostly_korean,
    is_non_translatable_symbols,
    should_skip_translation,
)
from pdf2html.services.translator.context import ContextMode, format_context_block

T = TypeVar("T")

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class TranslationError(Exception):
    """Base error raised during translation."""


class RetriableTranslationError(TranslationError):
    """Transient error (rate limit, timeout, 5xx) eligible for backoff retry."""


class ProviderUnavailableError(TranslationError):
    """Fatal provider error (missing API key, invalid auth, offline service)."""


def should_skip_item(item: TranslationItem, *, skip_korean: bool = True) -> bool:
    """Return True if a TranslationItem should be kept verbatim without calling a translator."""
    if item.kind in ("code", "image"):
        return True
    if is_non_translatable_symbols(item.text):
        return True
    if skip_korean and is_mostly_korean(item.text):
        return True
    return False


def chunk_translation_items(
    items: list[TranslationItem],
    max_chunk_chars: int = 1800,
) -> list[list[TranslationItem]]:
    """Group items into sequential chunks respecting a character budget.

    Guarantees:
    - Order of items is strictly preserved.
    - Every chunk has total `len(item.text)` <= `max_chunk_chars`, except when
      a single item alone exceeds `max_chunk_chars` (placed in its own 1-item chunk).
    """
    if not items:
        return []

    budget = max(1, max_chunk_chars)
    chunks: list[list[TranslationItem]] = []
    current: list[TranslationItem] = []
    current_chars = 0

    for item in items:
        item_len = len(item.text)
        if current and (current_chars + item_len > budget):
            chunks.append(current)
            current = [item]
            current_chars = item_len
        else:
            current.append(item)
            current_chars += item_len

    if current:
        chunks.append(current)

    return chunks


async def retry_with_backoff(
    operation: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    retriable_exceptions: tuple[type[BaseException], ...] = (RetriableTranslationError,),
) -> T:
    """Execute an async operation with exponential backoff on transient failures."""
    attempts = max(1, max_attempts)
    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except retriable_exceptions as exc:
            last_exc = exc
            if attempt >= attempts:
                break
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            await asyncio.sleep(delay)

    assert last_exc is not None
    raise last_exc


def build_llm_prompts(
    items: list[TranslationItem],
    *,
    source_lang: str = "auto",
    target_lang: str = "ko",
    context: TranslationContext | None = None,
    context_mode: ContextMode = "full",
) -> tuple[str, str]:
    """Build `(system_prompt, user_prompt)` for JSON-structured LLM translation."""
    lang_label = "Korean" if target_lang.lower().startswith("ko") else target_lang
    request_meta = context is not None and context_mode == "full"

    if request_meta:
        schema_instructions = (
            "Return ONLY a valid JSON object with this schema:\n"
            "{\n"
            '  "translations": { "<item_id>": "<translated text>", ... },\n'
            '  "new_glossary": { "<important source term>": "<Korean term>" },\n'
            '  "summary_update": "<concise 2-3 sentence Korean summary of document so far>"\n'
            "}\n"
            "- `translations` MUST contain every item ID from INPUT_ITEMS.\n"
            "- `new_glossary` (optional) should only include newly encountered key domain terms (0-6 entries).\n"
            "- `summary_update` (optional) should be under 300 characters in Korean."
        )
    else:
        schema_instructions = (
            "Return ONLY a valid JSON object with this schema:\n"
            "{\n"
            '  "translations": { "<item_id>": "<translated text>", ... }\n'
            "}\n"
            "- `translations` MUST contain every item ID from INPUT_ITEMS."
        )

    system_prompt = (
        f"You are a precise technical document translator translating into natural {lang_label}.\n"
        "Rules:\n"
        "1. Translate ONLY the entries listed under INPUT_ITEMS.\n"
        "2. NEVER translate or copy entries from the READ-ONLY REFERENCE CONTEXT section into `translations`.\n"
        "3. Preserve exact item IDs, numbers, formulas, inline code, URLs, and markdown symbols.\n"
        "4. Maintain consistent terminology and Korean writing tone throughout the document.\n"
        f"5. {schema_instructions}"
    )

    parts: list[str] = []
    if source_lang and source_lang.lower() != "auto":
        parts.append(f"Source language hint: {source_lang}")

    ctx_block = format_context_block(context, mode=context_mode)
    if ctx_block:
        parts.append(ctx_block)

    input_payload = [
        {"id": item.id, "kind": item.kind, "text": item.text}
        for item in items
    ]
    parts.append(
        "=== INPUT_ITEMS (TRANSLATE THESE) ===\n"
        + json.dumps(input_payload, ensure_ascii=False, indent=2)
    )

    return system_prompt, "\n\n".join(parts)


def _extract_json_object(raw_text: str) -> dict:
    """Extract a JSON object from raw LLM output (handles markdown fences and preamble)."""
    text = raw_text.strip()
    if not text:
        raise RetriableTranslationError("LLM returned an empty response.")

    # Direct JSON parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fenced JSON block
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    # Outermost braces fallback
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last > first:
        try:
            parsed = json.loads(text[first : last + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise RetriableTranslationError(
        f"LLM response did not contain a valid JSON object: {text[:200]!r}"
    )


def parse_llm_json_response(
    raw_text: str,
    expected_items: list[TranslationItem],
) -> TranslationResult:
    """Parse structured LLM JSON output with graceful fallbacks for smaller models."""
    data = _extract_json_object(raw_text)
    expected_ids = {item.id for item in expected_items}

    raw_translations = data.get("translations")
    if isinstance(raw_translations, dict):
        source_map = raw_translations
    elif isinstance(raw_translations, list):
        # Some small models emit [{"id": "...", "text": "..."}]
        source_map = {}
        for entry in raw_translations:
            if isinstance(entry, dict) and "id" in entry:
                val = (
                    entry.get("translation")
                    or entry.get("text")
                    or entry.get("translated")
                    or entry.get("ko")
                )
                if val is not None:
                    source_map[str(entry["id"])] = str(val)
    else:
        # Fallback: model returned a flat {item_id: translated_text} dict directly
        source_map = {
            k: v
            for k, v in data.items()
            if k in expected_ids and isinstance(v, (str, int, float))
        }

    translations: dict[str, str] = {}
    for item in expected_items:
        if item.id in source_map and source_map[item.id] is not None:
            translated_val = str(source_map[item.id]).strip()
            if translated_val:
                translations[item.id] = translated_val

    if expected_items and not translations:
        raise RetriableTranslationError(
            "LLM JSON response did not include any expected item IDs."
        )

    # Optional Tier 2 glossary (gracefully ignored if omitted or malformed)
    new_glossary: dict[str, str] = {}
    raw_glossary = data.get("new_glossary")
    if isinstance(raw_glossary, dict):
        for k, v in raw_glossary.items():
            ks = str(k).strip()
            vs = str(v).strip()
            if ks and vs:
                new_glossary[ks] = vs

    # Optional Tier 1 summary update (gracefully ignored if omitted or non-string)
    raw_summary = data.get("summary_update")
    summary_update: str | None = None
    if isinstance(raw_summary, str) and raw_summary.strip():
        summary_update = raw_summary.strip()

    return TranslationResult(
        translations=translations,
        new_glossary=new_glossary,
        summary_update=summary_update,
    )


class BaseTranslator(ABC):
    """Abstract base class implemented by every pluggable translation backend."""

    provider_id: str = ""
    display_name: str = ""
    requires_api_key: bool = False
    supports_context: bool = False

    @abstractmethod
    async def probe(self) -> ProviderStatus:
        """Check availability and return selectable models."""

    @abstractmethod
    async def translate_batch(
        self,
        items: list[TranslationItem],
        model: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ko",
        context: TranslationContext | None = None,
    ) -> TranslationResult:
        """Translate a batch of items to Korean, optionally using per-file context."""


__all__ = [
    "BaseTranslator",
    "ProviderUnavailableError",
    "RetriableTranslationError",
    "TranslationError",
    "TranslationItem",
    "TranslationResult",
    "build_llm_prompts",
    "chunk_translation_items",
    "is_mostly_korean",
    "is_non_translatable_symbols",
    "parse_llm_json_response",
    "retry_with_backoff",
    "should_skip_item",
    "should_skip_translation",
]
