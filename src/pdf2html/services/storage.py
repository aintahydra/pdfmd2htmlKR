"""Document storage, upload validation, directory reconciliation, and atomic cache IO."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from pdf2html.config import Settings
from pdf2html.models.document import DocumentMetadata, ExtractedDocument
from pdf2html.models.translation import TranslationCache, TranslationContext
from pdf2html.services.markdown_parser import parse_markdown
from pdf2html.services.pdf_parser import parse_pdf

DOC_ID_RE = re.compile(r"^[a-f0-9]{12}$")
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_UNSAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]")

PDF_EXTENSIONS = {".pdf"}
MARKDOWN_EXTENSIONS = {".md", ".markdown"}


class StorageError(Exception):
    """Base exception for storage layer errors."""


class InvalidFileError(StorageError):
    """Raised when an uploaded file has an unsupported format or invalid content."""


class FileTooLargeError(StorageError):
    """Raised when an uploaded file exceeds the configured upload size limit."""


class DocumentNotFoundError(StorageError):
    """Raised when a requested document ID or asset does not exist."""


def validate_doc_id(doc_id: str) -> str:
    """Validate that doc_id matches the strict 12-char lowercase hex format."""
    if not DOC_ID_RE.match(doc_id):
        raise ValueError(f"Invalid doc_id: {doc_id!r}")
    return doc_id


def sanitize_filename(filename: str, fallback_ext: str = ".pdf") -> str:
    """Strip directory traversal and unsafe characters from an uploaded filename."""
    base = Path(filename).name if filename else ""
    cleaned = _UNSAFE_FILENAME_RE.sub("_", base).strip(" .")
    if not cleaned:
        return f"document{fallback_ext}"
    return cleaned


def compute_doc_id(content: bytes) -> str:
    """Compute deterministic 12-char SHA-256 prefix for document content."""
    return hashlib.sha256(content).hexdigest()[:12]


def compute_file_doc_id(path: Path) -> str:
    """Compute deterministic 12-char SHA-256 prefix for a file on disk."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()[:12]


def make_translation_key(provider: str, model: str | None = None) -> str:
    """Create a filesystem-safe cache key `<provider>__<sanitized_model>`."""
    safe_provider = _UNSAFE_KEY_RE.sub("_", provider.strip().lower()) or "default"
    raw_model = (model or "default").strip()
    safe_model = _UNSAFE_KEY_RE.sub("_", raw_model) or "default"
    return f"{safe_provider}__{safe_model}"


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write raw bytes to `path` via sibling `.tmp` and `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_model(path: Path, model: BaseModel) -> None:
    """Atomically serialize a Pydantic model as UTF-8 JSON."""
    payload = model.model_dump_json(indent=2).encode("utf-8")
    atomic_write_bytes(path, payload)


class StorageService:
    """Manages source files in pdfs/ & markdown/ and derived caches under data/."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_directories()

    @property
    def pdf_dir(self) -> Path:
        return self.settings.pdf_dir_path

    @property
    def markdown_dir(self) -> Path:
        return self.settings.markdown_dir_path

    @property
    def data_dir(self) -> Path:
        return self.settings.data_dir_path

    def doc_cache_dir(self, doc_id: str) -> Path:
        validate_doc_id(doc_id)
        return self.data_dir / doc_id

    def images_dir(self, doc_id: str) -> Path:
        return self.doc_cache_dir(doc_id) / "images"

    def pages_dir(self, doc_id: str) -> Path:
        return self.doc_cache_dir(doc_id) / "pages"

    def translations_dir(self, doc_id: str) -> Path:
        return self.doc_cache_dir(doc_id) / "translations"

    def metadata_path(self, doc_id: str) -> Path:
        return self.doc_cache_dir(doc_id) / "metadata.json"

    def extracted_path(self, doc_id: str) -> Path:
        return self.doc_cache_dir(doc_id) / "extracted.json"

    def page_image_path(
        self, doc_id: str, page_num: int, kind: Literal["orig", "clean"]
    ) -> Path:
        validate_doc_id(doc_id)
        return self.pages_dir(doc_id) / f"{kind}_p{page_num:03d}.png"

    def translation_cache_path(
        self, doc_id: str, provider: str, model: str | None = None
    ) -> Path:
        validate_doc_id(doc_id)
        key = make_translation_key(provider, model)
        return self.translations_dir(doc_id) / f"{key}.json"

    def translation_context_path(
        self, doc_id: str, provider: str, model: str | None = None
    ) -> Path:
        validate_doc_id(doc_id)
        key = make_translation_key(provider, model)
        return self.translations_dir(doc_id) / f"{key}.context.json"

    def list_available_translations(self, doc_id: str) -> list[str]:
        """List cached translation keys for a document (excluding .context.json files)."""
        tdir = self.translations_dir(doc_id)
        if not tdir.is_dir():
            return []
        keys: list[str] = []
        for p in sorted(tdir.glob("*.json")):
            if p.name.endswith(".context.json"):
                continue
            keys.append(p.stem)
        return keys

    def _detect_doc_type(self, filename: str) -> Literal["pdf", "markdown"]:
        ext = Path(filename).suffix.lower()
        if ext in PDF_EXTENSIONS:
            return "pdf"
        if ext in MARKDOWN_EXTENSIONS:
            return "markdown"
        raise InvalidFileError(
            f"Unsupported file type '{ext or '(none)'}'. Supported: .pdf, .md, .markdown"
        )

    def _validate_content(
        self, content: bytes, doc_type: Literal["pdf", "markdown"]
    ) -> None:
        if not content:
            raise InvalidFileError("Uploaded file is empty.")
        if len(content) > self.settings.max_upload_bytes:
            raise FileTooLargeError(
                f"File exceeds maximum upload size of {self.settings.max_upload_mb} MB."
            )
        if doc_type == "pdf":
            if not content[:1024].lstrip().startswith(b"%PDF-"):
                raise InvalidFileError("Invalid PDF file: missing %PDF- header.")
        else:
            try:
                content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise InvalidFileError(
                    "Invalid Markdown file: file must be valid UTF-8 text."
                ) from exc

    def _scan_active_sources(self) -> dict[str, tuple[Path, Literal["pdf", "markdown"]]]:
        """Scan pdfs/ and markdown/ as authoritative source of truth.

        Returns mapping {doc_id: (path, doc_type)}. Duplicate manual files with
        identical SHA-256 map to the first sorted filename.
        """
        self.settings.ensure_directories()
        active: dict[str, tuple[Path, Literal["pdf", "markdown"]]] = {}

        candidates: list[tuple[Path, Literal["pdf", "markdown"]]] = []
        for path in sorted(self.pdf_dir.iterdir(), key=lambda p: p.name.lower()):
            if path.is_file() and path.suffix.lower() in PDF_EXTENSIONS:
                candidates.append((path, "pdf"))
        for path in sorted(self.markdown_dir.iterdir(), key=lambda p: p.name.lower()):
            if path.is_file() and path.suffix.lower() in MARKDOWN_EXTENSIONS:
                candidates.append((path, "markdown"))

        for path, doc_type in candidates:
            try:
                doc_id = compute_file_doc_id(path)
            except OSError:
                continue
            if doc_id not in active:
                active[doc_id] = (path, doc_type)

        return active

    def _unique_target_path(self, directory: Path, filename: str) -> Path:
        """Choose a non-colliding filename inside `directory`."""
        candidate = directory / filename
        if not candidate.exists():
            return candidate
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        counter = 2
        while True:
            nxt = directory / f"{stem}_{counter}{suffix}"
            if not nxt.exists():
                return nxt
            counter += 1

    async def _index_source(
        self,
        doc_id: str,
        source_path: Path,
        doc_type: Literal["pdf", "markdown"],
    ) -> DocumentMetadata:
        """Parse source file and atomically write extracted.json and metadata.json."""
        img_dir = self.images_dir(doc_id)
        if doc_type == "pdf":
            pages = await parse_pdf(source_path, img_dir)
        else:
            pages = await parse_markdown(
                source_path,
                img_dir,
                max_chunk_chars=self.settings.max_chunk_chars,
                markdown_root=self.markdown_dir,
            )

        stat = source_path.stat()
        metadata = DocumentMetadata(
            doc_id=doc_id,
            doc_type=doc_type,
            filename=source_path.name,
            file_size=stat.st_size,
            page_count=len(pages),
            has_scanned_pages=any(p.is_scanned for p in pages),
            created_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            available_translations=self.list_available_translations(doc_id),
        )
        extracted = ExtractedDocument(metadata=metadata, pages=pages)
        atomic_write_model(self.extracted_path(doc_id), extracted)
        atomic_write_model(self.metadata_path(doc_id), metadata)
        return metadata

    async def _ensure_indexed(
        self,
        doc_id: str,
        source_path: Path,
        doc_type: Literal["pdf", "markdown"],
    ) -> DocumentMetadata:
        """Load cached metadata (reconciling renames) or lazily index a new file."""
        meta_file = self.metadata_path(doc_id)
        ext_file = self.extracted_path(doc_id)

        if meta_file.is_file() and ext_file.is_file():
            try:
                meta = DocumentMetadata.model_validate_json(
                    meta_file.read_text(encoding="utf-8")
                )
                stat = source_path.stat()
                updated = False
                if meta.filename != source_path.name:
                    meta.filename = source_path.name
                    updated = True
                if meta.file_size != stat.st_size:
                    meta.file_size = stat.st_size
                    updated = True
                if meta.doc_type != doc_type:
                    meta.doc_type = doc_type
                    updated = True

                avail = self.list_available_translations(doc_id)
                meta.available_translations = avail

                if updated:
                    atomic_write_model(meta_file, meta)
                    # Keep extracted.json metadata consistent on rename
                    extracted = ExtractedDocument.model_validate_json(
                        ext_file.read_text(encoding="utf-8")
                    )
                    extracted.metadata = meta
                    atomic_write_model(ext_file, extracted)
                return meta
            except Exception:
                # Re-index if cache file was corrupted
                pass

        return await self._index_source(doc_id, source_path, doc_type)

    async def save_upload(self, filename: str, content: bytes) -> DocumentMetadata:
        """Validate and save an uploaded PDF or Markdown file, then index it."""
        doc_type = self._detect_doc_type(filename)
        self._validate_content(content, doc_type)

        safe_name = sanitize_filename(
            filename, fallback_ext=".pdf" if doc_type == "pdf" else ".md"
        )
        doc_id = compute_doc_id(content)

        # Deduplicate if an active file with identical SHA-256 already exists
        active = await asyncio.to_thread(self._scan_active_sources)
        if doc_id in active:
            existing_path, existing_type = active[doc_id]
            return await self._ensure_indexed(doc_id, existing_path, existing_type)

        target_dir = self.pdf_dir if doc_type == "pdf" else self.markdown_dir
        target_path = self._unique_target_path(target_dir, safe_name)
        await asyncio.to_thread(atomic_write_bytes, target_path, content)
        return await self._index_source(doc_id, target_path, doc_type)

    async def list_documents(self) -> list[DocumentMetadata]:
        """Reconcile pdfs/ and markdown/ and return metadata for all active documents."""
        active = await asyncio.to_thread(self._scan_active_sources)
        results: list[DocumentMetadata] = []
        for doc_id, (source_path, doc_type) in active.items():
            meta = await self._ensure_indexed(doc_id, source_path, doc_type)
            results.append(meta)
        results.sort(key=lambda m: m.created_at, reverse=True)
        return results

    async def get_source_path(
        self, doc_id: str
    ) -> tuple[Path, Literal["pdf", "markdown"]]:
        """Resolve the active source file for `doc_id` or raise DocumentNotFoundError."""
        validate_doc_id(doc_id)
        active = await asyncio.to_thread(self._scan_active_sources)
        entry = active.get(doc_id)
        if entry is None:
            raise DocumentNotFoundError(f"Document not found: {doc_id}")
        return entry

    async def get_document(self, doc_id: str) -> ExtractedDocument:
        """Return full extracted structure (metadata + pages/blocks) for `doc_id`."""
        source_path, doc_type = await self.get_source_path(doc_id)
        meta = await self._ensure_indexed(doc_id, source_path, doc_type)
        ext_file = self.extracted_path(doc_id)
        extracted = ExtractedDocument.model_validate_json(
            ext_file.read_text(encoding="utf-8")
        )
        extracted.metadata = meta
        return extracted

    async def delete_document(self, doc_id: str) -> None:
        """Delete the active source file and its derived data/<doc_id>/ directory."""
        source_path, _ = await self.get_source_path(doc_id)
        cache_dir = self.doc_cache_dir(doc_id)
        await asyncio.to_thread(source_path.unlink, True)
        await asyncio.to_thread(shutil.rmtree, cache_dir, True)

    def resolve_asset_path(self, doc_id: str, filename: str) -> Path:
        """Safely resolve an image/figure asset inside data/<doc_id>/images/."""
        validate_doc_id(doc_id)
        img_root = self.images_dir(doc_id).resolve()
        candidate = (img_root / filename).resolve()
        if not candidate.is_relative_to(img_root) or not candidate.is_file():
            raise DocumentNotFoundError(f"Asset not found: {filename}")
        return candidate

    def load_translation_cache(
        self, doc_id: str, provider: str, model: str | None = None
    ) -> TranslationCache | None:
        path = self.translation_cache_path(doc_id, provider, model)
        if not path.is_file():
            return None
        try:
            return TranslationCache.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def save_translation_cache(self, cache: TranslationCache) -> Path:
        path = self.translation_cache_path(cache.doc_id, cache.provider, cache.model)
        atomic_write_model(path, cache)
        return path

    def load_translation_context(
        self, doc_id: str, provider: str, model: str | None = None
    ) -> TranslationContext | None:
        path = self.translation_context_path(doc_id, provider, model)
        if not path.is_file():
            return None
        try:
            return TranslationContext.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except Exception:
            return None

    def save_translation_context(self, ctx: TranslationContext) -> Path:
        path = self.translation_context_path(ctx.doc_id, ctx.provider, ctx.model)
        atomic_write_model(path, ctx)
        return path

    def delete_translation(
        self, doc_id: str, provider: str, model: str | None = None
    ) -> bool:
        """Delete both cached translations and per-file rolling context for a provider/model."""
        cache_path = self.translation_cache_path(doc_id, provider, model)
        ctx_path = self.translation_context_path(doc_id, provider, model)
        deleted = False
        if cache_path.is_file():
            cache_path.unlink(missing_ok=True)
            deleted = True
        if ctx_path.is_file():
            ctx_path.unlink(missing_ok=True)
            deleted = True
        return deleted
