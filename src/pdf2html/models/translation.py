"""Translation provider, per-file context, cache, and SSE event models."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ProviderStatus(BaseModel):
    """Availability and selectable models reported by a translation provider."""

    provider_id: str
    display_name: str
    requires_api_key: bool
    supports_context: bool = False
    available: bool
    status_message: str
    models: list[str] = Field(default_factory=list)
    default_model: str = ""


class TranslationItem(BaseModel):
    """Single translatable text unit mapped to a block or table cell ID."""

    id: str
    text: str
    kind: str = "paragraph"


class ContextPair(BaseModel):
    """One recently translated (source -> target) pair for sliding tail continuity."""

    source: str
    target: str


class TranslationContext(BaseModel):
    """Bounded 3-tier per-file translation memory persisted alongside translations."""

    doc_id: str
    provider: str
    model: str
    tone: str = "자연스러운 한국어 기술 문어체(~한다/~이다)"
    summary: str = ""
    glossary: dict[str, str] = Field(default_factory=dict)
    recent_pairs: list[ContextPair] = Field(default_factory=list)


class TranslationResult(BaseModel):
    """Output returned by a translator backend for a single batch."""

    translations: dict[str, str] = Field(default_factory=dict)
    new_glossary: dict[str, str] = Field(default_factory=dict)
    summary_update: str | None = None


class TranslationCache(BaseModel):
    """Persisted page/block translation map in data/<doc_id>/translations/<key>.json."""

    doc_id: str
    provider: str
    model: str
    updated_at: str
    completed_pages: list[int] = Field(default_factory=list)
    translations: dict[str, str] = Field(default_factory=dict)


class PageTranslatedEvent(BaseModel):
    """SSE payload emitted when a page/section finishes translating."""

    page_num: int
    from_cache: bool
    translations: dict[str, str] = Field(default_factory=dict)
    completed_count: int
    total_pages: int


class ProgressEvent(BaseModel):
    """SSE payload emitted while a page/section is actively translating."""

    page_num: int
    status: str = "translating"
    completed_count: int
    total_pages: int


class ErrorEvent(BaseModel):
    """SSE payload emitted on transient or fatal translation errors."""

    page_num: int | None = None
    fatal: bool = False
    message: str


class CompleteEvent(BaseModel):
    """SSE payload emitted when all pages/sections have finished."""

    completed_count: int
    total_pages: int
