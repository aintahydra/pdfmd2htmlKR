"""Unit tests for StorageService: uploads, validation, reconciliation, caching, and security."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf2html.models.translation import ContextPair, TranslationCache, TranslationContext
from pdf2html.services.storage import (
    DocumentNotFoundError,
    FileTooLargeError,
    InvalidFileError,
    StorageService,
    validate_doc_id,
)
from tests.conftest import build_simple_pdf_bytes


async def test_upload_pdf_and_markdown_destinations(storage_service: StorageService) -> None:
    pdf_bytes = build_simple_pdf_bytes("First PDF document.")
    md_bytes = b"# Markdown Guide\n\nHello from markdown.\n"

    pdf_meta = await storage_service.save_upload("paper.pdf", pdf_bytes)
    md_meta = await storage_service.save_upload("guide.md", md_bytes)

    assert pdf_meta.doc_type == "pdf"
    assert (storage_service.pdf_dir / "paper.pdf").is_file()
    assert md_meta.doc_type == "markdown"
    assert (storage_service.markdown_dir / "guide.md").is_file()

    docs = await storage_service.list_documents()
    ids = {d.doc_id for d in docs}
    assert {pdf_meta.doc_id, md_meta.doc_id} == ids


async def test_upload_deduplication_and_non_overwrite(storage_service: StorageService) -> None:
    pdf_v1 = build_simple_pdf_bytes("Version 1 content")
    pdf_v2 = build_simple_pdf_bytes("Version 2 different content")

    m1 = await storage_service.save_upload("report.pdf", pdf_v1)
    # Identical bytes -> deduplicated, no second file
    m1_dup = await storage_service.save_upload("report_copy.pdf", pdf_v1)
    assert m1_dup.doc_id == m1.doc_id
    assert not (storage_service.pdf_dir / "report_copy.pdf").exists()

    # Same filename, different bytes -> suffixed, never overwrites original
    m2 = await storage_service.save_upload("report.pdf", pdf_v2)
    assert m2.doc_id != m1.doc_id
    assert m2.filename == "report_2.pdf"
    assert (storage_service.pdf_dir / "report.pdf").is_file()
    assert (storage_service.pdf_dir / "report_2.pdf").is_file()


async def test_upload_validation_and_sanitization(storage_service: StorageService) -> None:
    # Bad extension
    with pytest.raises(InvalidFileError):
        await storage_service.save_upload("malware.exe", b"MZ...")

    # Fake PDF header
    with pytest.raises(InvalidFileError):
        await storage_service.save_upload("fake.pdf", b"not actually a pdf")

    # Empty file
    with pytest.raises(InvalidFileError):
        await storage_service.save_upload("empty.md", b"")

    # Invalid UTF-8 markdown
    with pytest.raises(InvalidFileError):
        await storage_service.save_upload("bad.md", b"\xff\xfe\x00\x01")

    # Oversized file (> 5MB limit in test_settings)
    oversized = b"%PDF-1.4\n" + (b"0" * (6 * 1024 * 1024))
    with pytest.raises(FileTooLargeError):
        await storage_service.save_upload("huge.pdf", oversized)

    # Path traversal filename gets sanitized into pdfs/
    pdf_bytes = build_simple_pdf_bytes("Safe upload")
    meta = await storage_service.save_upload("../../etc/evil.pdf", pdf_bytes)
    assert meta.filename == "evil.pdf"
    assert (storage_service.pdf_dir / "evil.pdf").is_file()


async def test_reconciliation_manual_drop_rename_overwrite_delete(
    storage_service: StorageService,
) -> None:
    # 1. Manual drop into pdfs/ and markdown/
    manual_pdf = storage_service.pdf_dir / "manual.pdf"
    manual_pdf.write_bytes(build_simple_pdf_bytes("Manually dropped PDF"))
    manual_md = storage_service.markdown_dir / "notes.md"
    manual_md.write_text("# Manual Note\n\nSome content.", encoding="utf-8")

    docs = await storage_service.list_documents()
    assert len(docs) == 2
    pdf_doc = next(d for d in docs if d.doc_type == "pdf")
    old_id = pdf_doc.doc_id

    # Save a translation cache + context for the PDF
    cache = TranslationCache(
        doc_id=old_id,
        provider="ollama",
        model="qwen2.5:7b",
        updated_at="2026-12-26T00:00:00Z",
        completed_pages=[1],
        translations={"p1_b000": "수동으로 추가된 PDF"},
    )
    ctx = TranslationContext(
        doc_id=old_id,
        provider="ollama",
        model="qwen2.5:7b",
        summary="테스트 문서 요약",
        glossary={"PDF": "PDF"},
        recent_pairs=[ContextPair(source="Manually dropped PDF", target="수동으로 추가된 PDF")],
    )
    storage_service.save_translation_cache(cache)
    storage_service.save_translation_context(ctx)

    # 2. Manual rename (same SHA-256) preserves translations & context
    renamed_pdf = storage_service.pdf_dir / "renamed_manual.pdf"
    manual_pdf.rename(renamed_pdf)
    docs_after_rename = await storage_service.list_documents()
    renamed_meta = next(d for d in docs_after_rename if d.doc_id == old_id)
    assert renamed_meta.filename == "renamed_manual.pdf"
    assert "ollama__qwen2.5_7b" in renamed_meta.available_translations
    assert storage_service.load_translation_context(old_id, "ollama", "qwen2.5:7b") is not None

    # 3. Duplicate manual copy with identical bytes does not produce duplicate list entries
    dup_pdf = storage_service.pdf_dir / "zzz_duplicate.pdf"
    dup_pdf.write_bytes(renamed_pdf.read_bytes())
    docs_with_dup = await storage_service.list_documents()
    assert len(docs_with_dup) == 2
    dup_pdf.unlink()

    # 4. Manual overwrite (same filename, new bytes) omits orphaned old doc_id
    renamed_pdf.write_bytes(build_simple_pdf_bytes("Completely overwritten PDF v2"))
    docs_after_overwrite = await storage_service.list_documents()
    active_ids = {d.doc_id for d in docs_after_overwrite}
    assert old_id not in active_ids
    assert len(docs_after_overwrite) == 2

    # 5. Delete via service removes both source file and data/<doc_id>/
    md_doc = next(d for d in docs_after_overwrite if d.doc_type == "markdown")
    await storage_service.delete_document(md_doc.doc_id)
    assert not manual_md.exists()
    assert not storage_service.doc_cache_dir(md_doc.doc_id).exists()
    assert len(await storage_service.list_documents()) == 1


async def test_asset_path_traversal_and_doc_id_validation(storage_service: StorageService) -> None:
    meta = await storage_service.save_upload("doc.pdf", build_simple_pdf_bytes("Asset test"))
    img_dir = storage_service.images_dir(meta.doc_id)
    img_dir.mkdir(parents=True, exist_ok=True)
    (img_dir / "ok.png").write_bytes(b"png")

    assert storage_service.resolve_asset_path(meta.doc_id, "ok.png").name == "ok.png"

    with pytest.raises(DocumentNotFoundError):
        storage_service.resolve_asset_path(meta.doc_id, "../metadata.json")

    with pytest.raises(ValueError):
        validate_doc_id("../badid")

    with pytest.raises(ValueError):
        validate_doc_id("NOTHEX123456")
