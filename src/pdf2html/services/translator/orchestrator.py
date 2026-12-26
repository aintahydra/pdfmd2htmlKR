"""Page/section translation orchestrator with per-file context, locking, and atomic caching."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone

from pdf2html.config import Settings
from pdf2html.models.document import ContentBlock, PageData
from pdf2html.models.translation import (
    CompleteEvent,
    ErrorEvent,
    PageTranslatedEvent,
    ProgressEvent,
    TranslationCache,
    TranslationContext,
    TranslationItem,
)
from pdf2html.services.storage import StorageService, make_translation_key
from pdf2html.services.translator.base import (
    BaseTranslator,
    ProviderUnavailableError,
    TranslationError,
    chunk_translation_items,
    should_skip_item,
)
from pdf2html.services.translator.context import create_initial_context, update_context
from pdf2html.services.translator.registry import TranslatorRegistry

TranslationStreamEvent = (
    PageTranslatedEvent | ProgressEvent | ErrorEvent | CompleteEvent
)
DisconnectCheck = Callable[[], Awaitable[bool]]


def build_page_order(total_pages: int, start_page: int = 1) -> list[int]:
    """Build prioritized page sequence `[k..N, 1..k-1]` for 1-indexed pages."""
    if total_pages <= 0:
        return []
    k = max(1, min(start_page, total_pages))
    return list(range(k, total_pages + 1)) + list(range(1, k))


def extract_page_items(
    page: PageData,
    *,
    skip_korean: bool = True,
) -> tuple[list[TranslationItem], dict[str, str]]:
    """Split a page's blocks & table cells into translatable items and verbatim passthroughs."""
    items: list[TranslationItem] = []
    passthrough: dict[str, str] = {}

    for block in page.blocks:
        if block.kind == "table":
            if block.table_cells:
                for cell in block.table_cells:
                    cell_item = TranslationItem(
                        id=cell.id,
                        text=cell.text,
                        kind="table_cell",
                    )
                    if should_skip_item(cell_item, skip_korean=skip_korean):
                        passthrough[cell.id] = cell.text
                    else:
                        items.append(cell_item)
            elif block.table_rows:
                for r_idx, row in enumerate(block.table_rows):
                    for c_idx, cell_text in enumerate(row):
                        cell_id = f"{block.id}_r{r_idx}_c{c_idx}"
                        cell_item = TranslationItem(
                            id=cell_id,
                            text=cell_text,
                            kind="table_cell",
                        )
                        if should_skip_item(cell_item, skip_korean=skip_korean):
                            passthrough[cell_id] = cell_text
                        else:
                            items.append(cell_item)
            continue

        if block.kind == "image":
            if block.text:
                passthrough[block.id] = block.text
            continue

        block_item = TranslationItem(
            id=block.id,
            text=block.text,
            kind=block.kind,
        )
        if block.skip_translation or should_skip_item(
            block_item, skip_korean=skip_korean
        ):
            passthrough[block.id] = block.text
        else:
            items.append(block_item)

    return items, passthrough


def page_translation_ids(page: PageData) -> list[str]:
    """Return every block ID and table cell ID belonging to `page`."""
    ids: list[str] = []
    for block in page.blocks:
        if block.kind == "table":
            if block.table_cells:
                ids.extend(cell.id for cell in block.table_cells)
            elif block.table_rows:
                for r_idx, row in enumerate(block.table_rows):
                    for c_idx in range(len(row)):
                        ids.append(f"{block.id}_r{r_idx}_c{c_idx}")
        else:
            ids.append(block.id)
    return ids


def reconstruct_table_rows(
    block: ContentBlock,
    translations: dict[str, str],
) -> list[list[str]]:
    """Reconstruct a 2D list of translated table cells for a table ContentBlock."""
    if block.table_rows:
        rows = [list(row) for row in block.table_rows]
        if block.table_cells:
            for cell in block.table_cells:
                if 0 <= cell.row < len(rows) and 0 <= cell.col < len(rows[cell.row]):
                    rows[cell.row][cell.col] = translations.get(cell.id, cell.text)
        else:
            for r_idx, row in enumerate(rows):
                for c_idx, text in enumerate(row):
                    cell_id = f"{block.id}_r{r_idx}_c{c_idx}"
                    row[c_idx] = translations.get(cell_id, text)
        return rows

    if block.table_cells:
        max_r = max((c.row for c in block.table_cells), default=-1)
        max_c = max((c.col for c in block.table_cells), default=-1)
        grid = [["" for _ in range(max_c + 1)] for _ in range(max_r + 1)]
        for cell in block.table_cells:
            grid[cell.row][cell.col] = translations.get(cell.id, cell.text)
        return grid

    return []


class TranslationOrchestrator:
    """Coordinates page-by-page translation, locking, rolling context, and incremental caching."""

    def __init__(
        self,
        storage: StorageService,
        registry: TranslatorRegistry,
        settings: Settings,
    ) -> None:
        self.storage = storage
        self.registry = registry
        self.settings = settings
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _get_lock(self, doc_id: str, provider: str, model: str) -> asyncio.Lock:
        lock_key = (doc_id, make_translation_key(provider, model))
        lock = self._locks.get(lock_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[lock_key] = lock
        return lock

    def _slice_page_translations(
        self,
        page: PageData,
        cache: TranslationCache,
        *,
        skip_korean: bool,
    ) -> dict[str, str]:
        _, passthrough = extract_page_items(page, skip_korean=skip_korean)
        page_map: dict[str, str] = {}
        for item_id in page_translation_ids(page):
            if item_id in cache.translations:
                page_map[item_id] = cache.translations[item_id]
            elif item_id in passthrough:
                page_map[item_id] = passthrough[item_id]
        return page_map

    async def _translate_page_locked(
        self,
        *,
        doc_id: str,
        page: PageData,
        total_pages: int,
        translator: BaseTranslator,
        provider_id: str,
        resolved_model: str,
        skip_korean: bool,
        is_disconnected: DisconnectCheck | None,
    ) -> PageTranslatedEvent | None:
        """Check cache and, on miss, translate all chunks of `page` and persist atomically.

        Must be called while holding the per-(doc_id, provider, model) lock.
        Returns None if the client disconnected mid-page before completion.
        """
        cache = self.storage.load_translation_cache(doc_id, provider_id, resolved_model)
        if cache is None:
            cache = TranslationCache(
                doc_id=doc_id,
                provider=provider_id,
                model=resolved_model,
                updated_at=datetime.now(timezone.utc).isoformat(),
                completed_pages=[],
                translations={},
            )

        # Double-check cache after acquiring lock (another request may have completed this page)
        if page.page_num in cache.completed_pages:
            page_map = self._slice_page_translations(
                page, cache, skip_korean=skip_korean
            )
            return PageTranslatedEvent(
                page_num=page.page_num,
                from_cache=True,
                translations=page_map,
                completed_count=len(cache.completed_pages),
                total_pages=total_pages,
            )

        use_context = (
            translator.supports_context and self.settings.context_mode != "off"
        )
        ctx: TranslationContext | None = None
        if use_context:
            ctx = self.storage.load_translation_context(
                doc_id, provider_id, resolved_model
            )
            if ctx is None:
                ctx = create_initial_context(
                    doc_id=doc_id,
                    provider=provider_id,
                    model=resolved_model,
                    tone=self.settings.translation_tone,
                )

        items, passthrough = extract_page_items(page, skip_korean=skip_korean)
        chunks = chunk_translation_items(
            items, max_chunk_chars=self.settings.max_chunk_chars
        )

        page_translations: dict[str, str] = dict(passthrough)

        for chunk in chunks:
            if is_disconnected is not None and await is_disconnected():
                return None

            result = await translator.translate_batch(
                chunk,
                model=resolved_model,
                source_lang="auto",
                target_lang=self.settings.target_language,
                context=ctx if use_context else None,
            )

            for item in chunk:
                translated = result.translations.get(item.id)
                page_translations[item.id] = (
                    translated if translated is not None else item.text
                )

            if use_context and ctx is not None:
                ctx = update_context(
                    ctx,
                    chunk,
                    result,
                    mode=self.settings.context_mode,
                    max_glossary_terms=self.settings.max_glossary_terms,
                    tail_blocks=self.settings.context_tail_blocks,
                )

        # Merge and persist incrementally & atomically
        cache.translations.update(page_translations)
        if page.page_num not in cache.completed_pages:
            cache.completed_pages = sorted({*cache.completed_pages, page.page_num})
        cache.updated_at = datetime.now(timezone.utc).isoformat()

        await asyncio.to_thread(self.storage.save_translation_cache, cache)
        if use_context and ctx is not None:
            await asyncio.to_thread(self.storage.save_translation_context, ctx)

        return PageTranslatedEvent(
            page_num=page.page_num,
            from_cache=False,
            translations=page_translations,
            completed_count=len(cache.completed_pages),
            total_pages=total_pages,
        )

    async def stream_document_translation(
        self,
        doc_id: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        start_page: int = 1,
        skip_korean: bool = True,
        is_disconnected: DisconnectCheck | None = None,
    ) -> AsyncIterator[TranslationStreamEvent]:
        """Stream page-by-page translation events for a document."""
        provider_id = (provider or self.settings.default_provider).strip().lower()
        try:
            translator = self.registry.get(provider_id)
        except ProviderUnavailableError as exc:
            yield ErrorEvent(page_num=None, fatal=True, message=str(exc))
            return

        resolved_model = self.registry.resolve_model(provider_id, model)
        extracted = await self.storage.get_document(doc_id)
        pages_by_num = {p.page_num: p for p in extracted.pages}
        total_pages = len(extracted.pages)
        order = build_page_order(total_pages, start_page)

        lock = self._get_lock(doc_id, provider_id, resolved_model)

        for page_num in order:
            if is_disconnected is not None and await is_disconnected():
                return

            page = pages_by_num[page_num]

            # Fast peek to emit ProgressEvent before acquiring lock / calling LLM
            existing_cache = self.storage.load_translation_cache(
                doc_id, provider_id, resolved_model
            )
            already_cached = (
                existing_cache is not None and page_num in existing_cache.completed_pages
            )
            if not already_cached:
                completed_so_far = (
                    len(existing_cache.completed_pages) if existing_cache else 0
                )
                yield ProgressEvent(
                    page_num=page_num,
                    status="translating",
                    completed_count=completed_so_far,
                    total_pages=total_pages,
                )

            try:
                async with lock:
                    if is_disconnected is not None and await is_disconnected():
                        return
                    page_event = await self._translate_page_locked(
                        doc_id=doc_id,
                        page=page,
                        total_pages=total_pages,
                        translator=translator,
                        provider_id=provider_id,
                        resolved_model=resolved_model,
                        skip_korean=skip_korean,
                        is_disconnected=is_disconnected,
                    )
            except ProviderUnavailableError as exc:
                yield ErrorEvent(page_num=page_num, fatal=True, message=str(exc))
                return
            except TranslationError as exc:
                yield ErrorEvent(page_num=page_num, fatal=False, message=str(exc))
                continue
            except Exception as exc:
                yield ErrorEvent(
                    page_num=page_num,
                    fatal=False,
                    message=f"Unexpected translation error on page {page_num}: {exc}",
                )
                continue

            if page_event is None:
                return

            yield page_event

        final_cache = self.storage.load_translation_cache(
            doc_id, provider_id, resolved_model
        )
        completed_count = len(final_cache.completed_pages) if final_cache else 0
        yield CompleteEvent(completed_count=completed_count, total_pages=total_pages)
