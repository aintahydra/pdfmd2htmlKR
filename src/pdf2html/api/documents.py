"""Document upload, listing, page rendering, asset serving, and standalone HTML export API."""

from __future__ import annotations

import asyncio
import mimetypes
import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse

from pdf2html.api.deps import (
    get_app_settings,
    get_registry,
    get_storage,
    validated_doc_id,
)
from pdf2html.config import Settings
from pdf2html.models.document import DocumentMetadata, ExtractedDocument
from pdf2html.services.html_builder import build_standalone_html
from pdf2html.services.pdf_parser import render_page_image
from pdf2html.services.storage import (
    DocumentNotFoundError,
    FileTooLargeError,
    InvalidFileError,
    StorageService,
)
from pdf2html.services.translator import TranslatorRegistry

router = APIRouter(prefix="/api/documents", tags=["documents"])

_ASCII_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def _content_disposition(disposition: str, filename: str) -> str:
    """Build an RFC 5987 safe Content-Disposition header supporting Unicode filenames."""
    ascii_fallback = _ASCII_FILENAME_RE.sub("_", filename).strip("._") or "document"
    encoded = quote(filename, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


@router.get("", response_model=list[DocumentMetadata])
async def list_documents(
    storage: StorageService = Depends(get_storage),
) -> list[DocumentMetadata]:
    """List all active PDF and Markdown documents (reconciling pdfs/ and markdown/)."""
    return await storage.list_documents()


@router.post("", response_model=DocumentMetadata, status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_app_settings),
    storage: StorageService = Depends(get_storage),
) -> DocumentMetadata:
    """Upload a .pdf or .md file, persist it under pdfs/ or markdown/, and parse structure."""
    max_bytes = settings.max_upload_bytes
    chunks: list[bytes] = []
    total_size = 0

    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum upload size of {settings.max_upload_mb} MB.",
            )
        chunks.append(chunk)

    content = b"".join(chunks)
    try:
        return await storage.save_upload(file.filename or "", content)
    except FileTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InvalidFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{doc_id}", response_model=ExtractedDocument)
async def get_document(
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
) -> ExtractedDocument:
    """Return document metadata and extracted page/section blocks."""
    try:
        return await storage.get_document(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{doc_id}")
async def delete_document(
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
) -> dict[str, object]:
    """Delete the source file from pdfs/ or markdown/ and clean up its derived cache."""
    try:
        await storage.delete_document(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"deleted": True, "doc_id": doc_id}


@router.get("/{doc_id}/source")
async def get_document_source(
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
) -> FileResponse:
    """Stream the raw original .pdf or .md file."""
    try:
        source_path, doc_type = await storage.get_source_path(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    media_type = (
        "application/pdf" if doc_type == "pdf" else "text/markdown; charset=utf-8"
    )
    return FileResponse(
        path=source_path,
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition("inline", source_path.name)
        },
    )


@router.get("/{doc_id}/pdf")
async def get_document_pdf(
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
) -> FileResponse:
    """Stream the raw original PDF file (convenience alias for PDF documents)."""
    try:
        source_path, doc_type = await storage.get_source_path(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if doc_type != "pdf":
        raise HTTPException(
            status_code=400,
            detail="This document is not a PDF. Use /source to fetch Markdown content.",
        )

    return FileResponse(
        path=source_path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _content_disposition("inline", source_path.name)
        },
    )


@router.get("/{doc_id}/pages/{page_num}/image")
async def get_page_image(
    page_num: int,
    kind: Literal["orig", "clean"] = Query(default="orig"),
    doc_id: str = Depends(validated_doc_id),
    settings: Settings = Depends(get_app_settings),
    storage: StorageService = Depends(get_storage),
) -> FileResponse:
    """Render (lazily on demand) and serve an original or text-stripped PDF page PNG."""
    try:
        source_path, doc_type = await storage.get_source_path(doc_id)
        extracted = await storage.get_document(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if doc_type != "pdf":
        raise HTTPException(
            status_code=400,
            detail="Page images are only available for PDF documents.",
        )

    page_count = extracted.metadata.page_count
    if page_num < 1 or page_num > page_count:
        raise HTTPException(
            status_code=400,
            detail=f"page_num must be between 1 and {page_count}.",
        )

    page_data = next(
        (p for p in extracted.pages if p.page_num == page_num), None
    )
    output_path = storage.page_image_path(doc_id, page_num, kind)
    rendered_path = await render_page_image(
        source_path,
        page_num=page_num,
        kind=kind,
        output_path=output_path,
        dpi=settings.render_dpi,
        page_data=page_data,
    )
    return FileResponse(
        path=rendered_path,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/{doc_id}/assets/{filename:path}")
async def get_document_asset(
    filename: str,
    doc_id: str = Depends(validated_doc_id),
    storage: StorageService = Depends(get_storage),
) -> FileResponse:
    """Safely serve an extracted embedded image or figure asset for a document."""
    # Reject path traversal and nested path separators explicitly
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in Path(filename).parts
    ):
        raise HTTPException(status_code=400, detail="Invalid asset filename.")

    try:
        asset_path = storage.resolve_asset_path(doc_id, filename)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    mime, _ = mimetypes.guess_type(asset_path.name)
    return FileResponse(
        path=asset_path,
        media_type=mime or "application/octet-stream",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/{doc_id}/export/html")
async def export_document_html(
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    doc_id: str = Depends(validated_doc_id),
    settings: Settings = Depends(get_app_settings),
    storage: StorageService = Depends(get_storage),
    registry: TranslatorRegistry = Depends(get_registry),
) -> Response:
    """Download a self-contained translated Korean HTML file with inline CSS and Base64 images."""
    try:
        extracted = await storage.get_document(doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    provider_id = (provider or settings.default_provider).strip().lower()
    resolved_model = registry.resolve_model(provider_id, model)
    cache = storage.load_translation_cache(doc_id, provider_id, resolved_model)
    translations = cache.translations if cache is not None else {}

    html_content = await asyncio.to_thread(
        build_standalone_html,
        extracted,
        translations,
        images_dir=storage.images_dir(doc_id),
        provider=provider_id,
        model=resolved_model,
    )

    stem = Path(extracted.metadata.filename).stem or doc_id
    download_name = f"{stem}_ko.html"
    return Response(
        content=html_content,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": _content_disposition("attachment", download_name)
        },
    )
