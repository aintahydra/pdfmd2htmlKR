"""Translation cache management and SSE progressive translation streaming endpoints."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from pdf2html.api.deps import (
    get_app_settings,
    get_orchestrator,
    get_registry,
    get_storage,
    validated_doc_id,
)
from pdf2html.config import Settings
from pdf2html.models.translation import (
    CompleteEvent,
    ErrorEvent,
    PageTranslatedEvent,
    ProgressEvent,
    TranslationContext,
)
from pdf2html.services.storage import DocumentNotFoundError, StorageService
from pdf2html.services.translator import TranslationOrchestrator, TranslatorRegistry

router = APIRouter(prefix="/api/documents", tags=["translations"])


class TranslationStateResponse(BaseModel):
    """Response payload for GET /api/documents/{doc_id}/translations."""

    doc_id: str
    provider: str
    model: str
    cached: bool
    completed_pages: list[int] = Field(default_factory=list)
    total_pages: int
    translations: dict[str, str] = Field(default_factory=dict)
    updated_at: str | None = None
    context: TranslationContext | None = None


def _sse_event_name(
    event: PageTranslatedEvent | ProgressEvent | ErrorEvent | CompleteEvent,
) -> str:
    if isinstance(event, PageTranslatedEvent):
        return "page_translated"
    if isinstance(event, ProgressEvent):
        return "progress"
    if isinstance(event, ErrorEvent):
        return "error"
    return "complete"


@router.get("/{doc_id}/translations", response_model=TranslationStateResponse)
async def get_translations(
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    doc_id: str = Depends(validated_doc_id),
    settings: Settings = Depends(get_app_settings),
    storage: StorageService = Depends(get_storage),
    registry: TranslatorRegistry = Depends(get_registry),
) -> TranslationStateResponse:
    """Fetch cached translations and per-file rolling context for a provider/model."""
    try:
        extracted = await storage.get_document(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    provider_id = (provider or settings.default_provider).strip().lower()
    resolved_model = registry.resolve_model(provider_id, model)
    cache = storage.load_translation_cache(doc_id, provider_id, resolved_model)
    ctx = storage.load_translation_context(doc_id, provider_id, resolved_model)

    return TranslationStateResponse(
        doc_id=doc_id,
        provider=provider_id,
        model=resolved_model,
        cached=cache is not None,
        completed_pages=cache.completed_pages if cache else [],
        total_pages=extracted.metadata.page_count,
        translations=cache.translations if cache else {},
        updated_at=cache.updated_at if cache else None,
        context=ctx,
    )


@router.delete("/{doc_id}/translations")
async def delete_translations(
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    doc_id: str = Depends(validated_doc_id),
    settings: Settings = Depends(get_app_settings),
    storage: StorageService = Depends(get_storage),
    registry: TranslatorRegistry = Depends(get_registry),
) -> dict[str, object]:
    """Clear cached translations and per-file context before Re-translate."""
    try:
        await storage.get_source_path(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    provider_id = (provider or settings.default_provider).strip().lower()
    resolved_model = registry.resolve_model(provider_id, model)
    deleted = storage.delete_translation(doc_id, provider_id, resolved_model)
    return {
        "deleted": deleted,
        "doc_id": doc_id,
        "provider": provider_id,
        "model": resolved_model,
    }


@router.get("/{doc_id}/translate/stream")
async def stream_translation(
    request: Request,
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    start_page: int = Query(default=1, ge=1),
    skip_korean: bool = Query(default=True),
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
    orchestrator: TranslationOrchestrator = Depends(get_orchestrator),
) -> StreamingResponse:
    """Idempotent/resumable SSE endpoint streaming page-by-page Korean translations."""
    # Verify document exists before opening the SSE response stream
    try:
        await storage.get_source_path(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def event_generator() -> AsyncIterator[str]:
        async for event in orchestrator.stream_document_translation(
            doc_id,
            provider=provider,
            model=model,
            start_page=start_page,
            skip_korean=skip_korean,
            is_disconnected=request.is_disconnected,
        ):
            name = _sse_event_name(event)
            payload = event.model_dump_json()
            yield f"event: {name}\ndata: {payload}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
