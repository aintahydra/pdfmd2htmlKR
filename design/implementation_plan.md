# PDF & Markdown to Korean HTML Web System — Implementation Plan

This plan breaks the build into 6 focused phases, progressing from project scaffolding & TOML configuration to a fully working, tested local web application supporting PDF & Markdown rendering, pluggable Korean translation backends, and bounded 3-tier per-file translation context.

---

## Phase 1: Project Scaffolding & Configuration

**Goal**: Establish a clean Python package installable via both `uv` and `python -m venv`, with layered `config.toml` + `.env` configuration and directory structure ready.

### Tasks
1. Create `pyproject.toml` with:
   - `[build-system]` using `hatchling` and `[tool.hatch.build.targets.wheel] packages = ["src/pdf2html"]` so `src/` layout works seamlessly with both `uv` and `python -m venv` + `pip install -e .`
   - Project metadata (`pdf2html`, Python `>=3.11`)
   - Core dependencies: `fastapi`, `uvicorn[standard]`, `pymupdf`, `markdown-it-py`, `pydantic`, `pydantic-settings`, `python-multipart`, `httpx`, `deep-translator`, `google-genai`, `openai`, `deepl`
   - Dev dependencies: `pytest`, `pytest-asyncio`
   - Console entry point: `pdf2html = "pdf2html.main:run"`
2. Create `.gitignore` (ignoring `.venv/`, `data/`, `.env`, `config.toml` or local overrides, `__pycache__/`, `.pytest_cache/`, uploaded `pdfs/*.pdf` and `markdown/*.md` while keeping `.gitkeep`).
3. Create `config.example.toml` (documenting `[server]`, `[storage]`, `[translation]` chunk/context settings, and `[providers.ollama]` endpoint/model/timeout/`num_ctx`) and `.env.example` (for optional API secrets).
4. Create `pdfs/.gitkeep` and `markdown/.gitkeep` so both upload folders exist out of the box.
5. Implement `src/pdf2html/config.py` using stdlib `tomllib` + `pydantic-settings` with layered precedence (`defaults < config.toml < .env / env vars`) and path resolution (`pdfs/`, `markdown/`, `data/`, `web/`).
6. Implement minimal `src/pdf2html/main.py` (`create_app()`, `/api/health`, `run()` CLI with `--config`, `--host`, `--port`, `--reload`).
7. Run `uv sync` to create the virtual environment and generate `uv.lock`.

### Verification
- `uv run python -c "import pdf2html, fitz, fastapi, markdown_it; print('OK')"` succeeds.
- Verify layered `config.toml` + env loading and `uv run pdf2html --help` work cleanly.

---

## Phase 2: Data Models, Storage & Document Parsers (PDF + Markdown)

**Goal**: Handle `.pdf` (under `pdfs/`) and `.md` (under `markdown/`) uploads/discovery and accurately extract unified structured blocks, tables, images, logical sections, and clean text-stripped PDF page backgrounds.

### Tasks
1. Implement Pydantic schemas in `src/pdf2html/models/document.py` (`doc_type: pdf|markdown`, `TableCell` with cell-level `BBox`, `blockquote`, `code_lang`) and `src/pdf2html/models/translation.py` (`ProviderStatus`, `TranslationContext`, `TranslationResult`, cache & SSE event schemas).
2. Implement `src/pdf2html/services/storage.py`:
   - Filename sanitization, validation (`.pdf` magic bytes `%PDF-`; `.md`/`.markdown` UTF-8 text), size limit check, `doc_id` validation (`^[a-f0-9]{12}$`), and SHA-256 `doc_id` generation.
   - Save uploaded files into `pdfs/` or `markdown/` without silent overwrites.
   - Reconcile `pdfs/` and `markdown/` as source of truth (auto-discover new files, handle renames/overwrites/deletions/duplicate hashes, ignore orphaned caches).
   - Atomic JSON read/write (`.tmp` + `os.replace`) for `metadata.json`, `extracted.json`, translation caches, and per-file context files under `data/<doc_id>/`.
   - Delete document + cache cleanly.
3. Implement `src/pdf2html/services/pdf_parser.py` (all CPU-bound PyMuPDF calls designed to run via `asyncio.to_thread` with fresh per-call `fitz.Document` handles):
   - Extract text blocks with bounding boxes, normalized `%` coordinates in visual `page.rect` space (handling rotated pages), and dominant block font styles via PyMuPDF.
   - Implement multi-column reading-order sort, line-merge, and hyphenation repair.
   - Classify headings (`h1`–`h3`), paragraphs, list items, monospace code blocks, and Korean-already blocks.
   - Detect tables (`page.find_tables()`), extract `table_rows`, `table_has_header`, and per-cell `table_cells` bboxes (`table.cells`), and suppress overlapping raw text blocks.
   - Extract meaningful embedded images to `data/<doc_id>/images/`.
   - Implement lazy on-demand rendering (guarded by per-`(doc_id, page_num, kind)` locks + atomic file writes):
     - `orig_p{NNN}.png` (original page image)
     - `clean_p{NNN}.png` (text-stripped background redacting both text block bboxes and `table_cells` bboxes using `add_redact_annot(..., fill=False)` + `apply_redactions(images=PDF_REDACT_IMAGE_NONE, graphics=PDF_REDACT_LINE_ART_NONE)`).
   - Detect scanned pages (`is_scanned=True`).
4. Implement `src/pdf2html/services/markdown_parser.py`:
   - Parse CommonMark + GFM tables with `markdown-it-py` into unified `ContentBlock`s (`heading`, `paragraph`, `list_item`, `blockquote`, `code` with `skip_translation=True`, `table`, `image`).
   - Group blocks into logical virtual sections (`PageData` chunks respecting `max_chunk_chars` and heading boundaries).
   - Resolve relative local image links safely into document assets while keeping external URLs intact.

### Verification
- Unit tests in `tests/test_storage.py`, `tests/test_pdf_parser.py`, and `tests/test_markdown_parser.py` using synthetic PDFs and rich Markdown documents (headings, lists, GFM tables, fenced code, blockquotes, images).
- Confirm `.pdf` uploads land in `pdfs/`, `.md` uploads land in `markdown/`, reconciliation handles renames/deletions, PDF tables capture per-cell bboxes, `clean_p001.png` removes text pixels while preserving drawn shapes/images, and Markdown fenced code blocks set `skip_translation=True`.

---

## Phase 3: Pluggable Translation Engine & Per-File Context Memory

**Goal**: Build the multi-backend Korean translation service with step-by-step chunking, bounded 3-tier per-file `TranslationContext`, caching, retries, and streaming progress.

### Tasks
1. Implement `src/pdf2html/services/translator/context.py`:
   - `TranslationContext` model & bounded updater (Tier 1 Rolling Summary capped at ~350 chars, Tier 2 Per-File Glossary capped at `max_glossary_terms` + Tone Lock, Tier 3 deterministic Sliding Tail Window of `context_tail_blocks` recent source→Korean pairs).
   - Prompt formatter generating a clearly delimited `READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE)` section respecting `context_mode` (`full` | `sliding` | `off`).
   - Atomic per-file persistence (`data/<doc_id>/translations/<provider>__<model>.context.json`).
2. Implement `src/pdf2html/services/translator/base.py`:
   - `BaseTranslator` ABC (`async def probe() -> ProviderStatus`, `async def translate_batch(..., context=...) -> TranslationResult`) and `TranslationItem` model.
   - Step-by-step character-budget chunker (`max_chunk_chars`, default 1,800 chars).
   - Exponential backoff retry helper & Korean-text skip heuristic.
3. Implement concrete backends:
   - `google_free.py`: `deep-translator` (`GoogleTranslator`) — works immediately with zero API key (`supports_context = False`).
   - `gemini.py`: `google-genai` structured JSON translation with 3-tier context support.
   - `openai_compat.py`: `openai.AsyncOpenAI` supporting OpenAI & custom `OPENAI_BASE_URL` with 3-tier context support.
   - `deepl.py`: `deepl` batch translation to `KO` (`supports_context = False`).
   - `ollama.py`: `httpx` async client configured from `config.toml` (`base_url`, `model`, `timeout_seconds`, `num_ctx`), querying `/api/tags` (with 2s timeout in `probe()`) and `/api/chat` (JSON mode with graceful fallback if a small model omits optional glossary/summary fields).
4. Implement `src/pdf2html/services/translator/registry.py`:
   - Discover providers, run concurrent `probe()` calls, expose model lists, and instantiate selected provider.
5. Implement page/section-level translation orchestrator with per-`(doc_id, provider, model)` `asyncio.Lock`, `start_page` ordering (`[k..N, 1..k-1]`), rolling per-file context accumulation across chunks/pages, and atomic incremental cache + context persistence.

### Verification
- Unit tests in `tests/test_translators.py` with mocked HTTP/SDK responses covering:
  - Step-by-step chunking & ID-mapping preservation
  - 3-tier per-file `TranslationContext` accumulation, size bounding (summary/glossary/tail caps), `sliding` vs `full` vs `off` modes, graceful fallback when a small LLM omits metadata, and isolation across different files
  - Table cell translation & reconstruction
  - Skip-already-Korean and skip-code behavior
  - Incremental cache + context read/write & resume
  - Graceful error handling when an API key is missing or Ollama is offline.

---

## Phase 4: FastAPI Backend & Streaming Endpoints

**Goal**: Expose all document management, asset serving, provider listing, SSE translation streaming, and HTML export endpoints.

### Tasks
1. Implement `src/pdf2html/services/html_builder.py`:
   - Build safe, `html.escape()`-escaped structured Korean HTML for Side-by-Side view and truly self-contained standalone `.html` export (inline CSS + Base64-inlined extracted images).
2. Implement `src/pdf2html/api/providers.py`:
   - `GET /api/providers` returning available backends, status messages, and models.
3. Implement `src/pdf2html/api/documents.py` (with strict `doc_id` regex, `page_num` bounds, `is_relative_to()` asset path checks, and `asyncio.to_thread` offloading):
   - `GET /api/documents`, `POST /api/documents`, `GET /api/documents/{doc_id}`, `DELETE /api/documents/{doc_id}`
   - `GET /api/documents/{doc_id}/pdf`
   - `GET /api/documents/{doc_id}/pages/{page_num}/image?kind=orig|clean`
   - `GET /api/documents/{doc_id}/assets/{filename}`
   - `GET /api/documents/{doc_id}/export/html?provider=...&model=...`
4. Implement `src/pdf2html/api/translate.py`:
   - `GET /api/documents/{doc_id}/translations` (fetch cached translations)
   - `DELETE /api/documents/{doc_id}/translations` (clear cached translations before Re-translate)
   - `GET /api/documents/{doc_id}/translate/stream` (idempotent/resumable SSE streaming `page_translated`, `progress`, `error`, `complete` events, checking `await request.is_disconnected()` before each page/batch, supporting `provider`, `model`, `start_page` query params).
5. Implement `src/pdf2html/main.py`:
   - Wire routers, mount `web/` static files, serve `index.html` at `/`, add `run()` CLI entry point (`uvicorn`).

### Verification
- Integration tests in `tests/test_api.py` via FastAPI `TestClient` / `httpx.AsyncClient` testing upload -> list -> page image fetch -> SSE translation stream (mock provider) -> cache reuse -> delete translation cache -> standalone HTML export (verifying Base64 embedded images & XSS escaping) -> path traversal rejection -> delete document.

---

## Phase 5: Web UI (Dual-Mode Renderer)

**Goal**: Build a responsive, polished local browser interface with zero build tooling.

### Tasks
1. Create `web/index.html` & `web/css/styles.css`:
   - Clean layout: collapsible left document library sidebar + top toolbar + main dual-mode viewport.
   - Toolbar controls:
     - View mode toggle (`Side-by-Side` | `Layout-Preserving`)
     - Translation provider & model dropdowns (with availability badges)
     - `Translate` / `Re-translate` (calls `DELETE /translations` then streams) / `Cancel` controls, "Auto-translate on open" toggle (default ON), and live progress bar
     - Zoom controls, font-size control, "Show Original on Hover" toggle, and "Export HTML" button.
   - Korean-friendly typography (`Pretendard` / `Noto Sans KR` / system Korean fallback).
2. Implement `web/js/library.js`:
   - Drag-and-drop & file-picker upload for `.pdf` and `.md` files to `POST /api/documents`.
   - Document list showing file type badge (`PDF` / `MD`), filename, page/section count, cached translation badges, and delete action.
3. Implement `web/js/viewer_sidebyside.js`:
   - Left pane: lazy-loaded original PDF page images + interactive SVG bounding-box overlay (for PDFs), or rendered original structured Markdown HTML (for Markdown).
   - Right pane: structured Korean HTML blocks (`h1`–`h6`, `p`, `ul`, `blockquote`, `table`, `code`, `figure`) rendered safely via `textContent` / DOM builders (never raw `innerHTML` on untrusted text).
   - Bidirectional block hover highlighting and synchronized scrolling.
   - Loading shimmer/skeleton on untranslated pages/sections while SSE streams results in.
4. Implement `web/js/viewer_overlay.js`:
   - **PDFs (Layout-Preserving)**: Renders each page's `clean_p{NNN}.png` with absolutely positioned Korean text blocks and per-cell `TableCell` overlays using normalized percentages (with opaque HTML `<table>` fallback when cell bboxes are absent), plus Korean font auto-fit and hover tooltip for original text.
   - **Markdown (Clean Reader)**: Renders a clean single-column Korean article view with preserved code blocks, tables, images, and hover tooltip for original Markdown text.
5. Implement `web/js/app.js`:
   - Coordinate state, auto-translate on upload/open, `EventSource` SSE listener (explicitly closing on `complete` and fatal `error`), view switching without re-translating, and clear error/toast notifications (including scanned-PDF alerts).

### Verification
- Launch locally with `uv run pdf2html`.
- Manually test in browser (or automated headless check):
  - Upload a real English PDF -> verify file appears under `pdfs/`.
  - Watch progressive Korean translation stream page-by-page.
  - Switch between Side-by-Side view and Layout-Preserving view.
  - Verify block hover synchronization, zoom, caching on reload, and HTML export.

---

## Phase 6: Documentation & Final Verification

**Goal**: Ensure smooth setup for both `uv` and `python-venv` workflows and verify the full test suite passes cleanly.

### Tasks
1. Write a concise `README.md` covering:
   - Setup & run commands for both `uv` and `python -m venv`.
   - How to configure optional API keys (`.env`) or local Ollama.
   - Overview of UI features and directory layout (`pdfs/`).
2. Run full test suite (`uv run pytest -v`) and verify zero warnings/failures.
3. Perform an end-to-end smoke test against the live local server (`uv run pdf2html`) uploading a sample PDF into `pdfs/`, verifying SSE Korean translation, `orig`/`clean` page PNGs, static UI delivery, and standalone HTML export.
4. Verify standard `python -m venv` + `pip install -e .` compatibility (in a temporary venv or dry check) so both package management paths work cleanly.

---

## Implementation Order & Dependencies

```mermaid
flowchart TD
    P1["Phase 1: Scaffolding & Config"] --> P2["Phase 2: Storage & PDF Parser"]
    P1 --> P3["Phase 3: Pluggable Translators"]
    P2 --> P4["Phase 4: FastAPI & SSE API"]
    P3 --> P4
    P4 --> P5["Phase 5: Web UI (Dual-Mode)"]
    P5 --> P6["Phase 6: README & End-to-End Verification"]
```

Phases 2 and 3 are independent once Phase 1 is complete and can be implemented in parallel.
