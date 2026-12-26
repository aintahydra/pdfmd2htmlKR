# PDF & Markdown to Korean HTML Web System — Design Document

## 1. Overview & Goals

This system is a local-first web application that lets users upload **PDF (`.pdf`)** and **Markdown (`.md`)** files through a browser UI, stores them locally under `pdfs/` and `markdown/`, extracts their structure and visual layout, translates their contents into Korean using pluggable translation backends with **per-file rolling translation context**, and renders the translated documents directly in the browser.

### Core Requirements
- **Local Web UI**: Browser-based interface served locally via Python (`127.0.0.1:8000` by default), with zero Node.js build step required.
- **Python Environment Management**: Standard `pyproject.toml` supporting both `uv` (`uv sync` / `uv run`) and standard `python -m venv` + `pip`.
- **User Configuration (`config.toml`)**: Human-friendly TOML configuration file (with `config.example.toml` template) for configuring Ollama endpoint/model, chunk size, translation context behavior, and storage directories, layered with `.env` / environment variables for secrets.
- **Document Upload & Storage**: Upload `.pdf` files (stored under `pdfs/`) and `.md` files (stored under `markdown/`) via drag-and-drop or file picker; files placed manually in either directory are auto-discovered.
- **Korean Translation with Per-File Context**: Pluggable multi-backend architecture supporting LLM APIs (Gemini, OpenAI / OpenAI-compatible), translation APIs (DeepL, free Google Translate via `deep-translator` as a zero-config default), and local offline models (Ollama), with a **bounded 3-tier per-file `TranslationContext`** so step-by-step chunk translation preserves terminology, pronouns, and narrative continuity even on small local models.
- **Dual-Mode Browser Rendering**:
  1. **Side-by-Side View** (PDF & Markdown): Original PDF pages (or rendered original Markdown HTML) on the left paired with translated, structured Korean HTML (headings, paragraphs, lists, blockquotes, tables, code blocks, figures) on the right, with section/page and block hover synchronization.
  2. **Layout-Preserving View (PDF) / Clean Reader View (Markdown)**: For PDFs, visual PDF pages with original text cleanly stripped and translated Korean text overlaid in-place at the original bounding boxes. For Markdown, a distraction-free single-column Korean article view with "Show Original on Hover" toggle.

---

## 2. System Architecture

### 2.1 High-Level Component Diagram

```mermaid
flowchart LR
    User["User Browser\n(Vanilla HTML/CSS/JS)"]

    subgraph Backend["Local Python Server (FastAPI + Uvicorn)"]
        API["REST & SSE API Layer\n(/api/documents, /api/translate, /api/providers)"]
        Storage["Storage Service\n(pdfs/, markdown/ & data/ cache)"]
        Parser["Document Parsers\n(PyMuPDF for PDF, markdown-it-py for MD)"]
        HTMLGen["HTML & Overlay Builder"]
        TReg["Translator Registry\n& Per-File Context Orchestrator"]
    end

    subgraph Providers["Pluggable Translation Backends"]
        P1["Google Translate\n(deep-translator, zero-config)"]
        P2["Gemini API\n(google-genai)"]
        P3["OpenAI / Compatible API"]
        P4["DeepL API"]
        P5["Local Ollama\n(HTTP API + config.toml)"]
    end

    subgraph Disk["Local Filesystem"]
        PDFDir["pdfs/ & markdown/\n(Uploaded Original Documents)"]
        CacheDir["data/<doc_id>/\n(extracted.json, pages/, images/, translations/, context)"]
    end

    User <-->|HTTP / JSON / SSE| API
    API --> Storage
    API --> Parser
    API --> HTMLGen
    API --> TReg
    Storage <--> PDFDir
    Storage <--> CacheDir
    Parser --> CacheDir
    TReg --> P1 & P2 & P3 & P4 & P5
```

### 2.2 End-to-End Request Flow

```mermaid
sequenceDiagram
    participant U as Browser UI
    participant A as FastAPI Backend
    participant P as PyMuPDF Parser
    participant T as Translator Backend
    participant D as Disk (pdfs/ & data/)

    U->>A: POST /api/documents (multipart PDF)
    A->>D: Validate PDF & save to pdfs/<filename>.pdf
    A->>P: Parse structure, bboxes, images, tables (asyncio.to_thread)
    P->>D: Write data/<doc_id>/extracted.json & assets
    A-->>U: 201 Created (DocumentMetadata)

    Note over U,A: Auto-starts translation on open/upload (configurable in UI)
    U->>A: GET /api/documents/{id}/translate/stream?provider=...&model=...&start_page=1
    loop Ordered pages [start_page..N, 1..start_page-1]
        A->>A: Check request.is_disconnected()
        A->>D: Check translation cache for (doc_id, provider, model)
        alt Cache Hit
            D-->>A: Cached translated page blocks
        else Cache Miss (under per-key asyncio.Lock)
            A->>T: Translate batched page blocks -> Korean
            T-->>A: Translated blocks (ID-mapped)
            A->>D: Atomically write updated cache (.tmp + os.replace)
        end
        A-->>U: SSE event: page_translated (page payload)
        U->>U: Render page in Side-by-Side or Overlay view
    end
    A-->>U: SSE event: complete (client closes EventSource)
```

---

## 3. Technology Stack

| Layer | Choice | Rationale |
|---|---|---|
| **Runtime & Packaging** | Python 3.11+, `uv` + PEP 621 `pyproject.toml` | Fast lockfile workflow via `uv` while remaining 100% compatible with `python -m venv` + `pip`. |
| **Web Framework** | FastAPI + Uvicorn | Async support, native SSE streaming (`StreamingResponse`), clean OpenAPI docs, automatic Pydantic validation. |
| **PDF Engine** | PyMuPDF (`pymupdf` / `fitz`) | Fast, self-contained C-backed wheel (no Poppler/Ghostscript system dependencies), accurate bounding-box extraction, table detection (`find_tables`), image extraction, and clean text-only redaction for layout-preserving backgrounds. |
| **Markdown Engine** | `markdown-it-py` | Pure-Python CommonMark + GFM table/strikethrough parser providing an exact token stream to map Markdown into the unified `ContentBlock` model without breaking fenced code blocks or math. |
| **Frontend** | Vanilla HTML5, CSS3, ES Modules JS | Zero Node.js/npm build step; served directly by FastAPI `StaticFiles`. Lightweight, fast startup, easy to maintain. |
| **Translation SDKs** | `deep-translator`, `google-genai`, `openai`, `deepl`, `httpx` | Broad pluggable coverage from zero-key quickstart (`deep-translator`) to high-accuracy LLMs and fully offline Ollama. |
| **Configuration** | `config.toml` (`tomllib`) + `pydantic-settings` + `.env` | Native Python 3.11+ TOML config for Ollama endpoints, models, chunk sizes, and context tuning, layered cleanly with `.env` / environment variables for API keys. |
| **Testing** | `pytest`, `pytest-asyncio`, `httpx` (`TestClient`) | Fast unit and API integration tests with synthetic PDFs generated via PyMuPDF. |

---

## 4. Directory Structure

```text
pdf2html/
├── design/
│   ├── design.md
│   └── implementation_plan.md
├── pdfs/                             # Uploaded & user-placed original PDFs
├── markdown/                         # Uploaded & user-placed original Markdown (.md) files
├── data/                             # Derived cache & extracted assets (gitignored)
│   └── <doc_id>/
│       ├── metadata.json             # Doc type (pdf|markdown), filename, sha256, section/page count
│       ├── extracted.json            # Structured pages/sections, blocks, bboxes, tables, images
│       ├── pages/                    # (PDF only) Rendered page PNGs
│       │   ├── orig_p001.png         # High-DPI render of original page
│       │   └── clean_p001.png        # Text-stripped background for overlay mode
│       ├── images/
│       │   └── img_p001_00.png       # Extracted embedded images/figures
│       └── translations/
│           ├── <provider>__<model>.json          # Cached translated blocks
│           └── <provider>__<model>.context.json  # Per-file 3-tier rolling translation context
├── src/
│   └── pdf2html/
│       ├── __init__.py
│       ├── main.py                   # FastAPI app factory, static mount, CLI entry point
│       ├── config.py                 # Layered config loader (defaults < config.toml < .env/env)
│       ├── models/
│       │   ├── document.py           # Document, Page, Block, TableCell, Image models
│       │   └── translation.py        # ProviderStatus, TranslationContext, Cache & SSE schemas
│       ├── services/
│       │   ├── storage.py            # pdfs/ & markdown/ ingestion, discovery, sanitization, atomic cache IO
│       │   ├── pdf_parser.py         # PyMuPDF extraction, column sort, table/image extract, clean bg
│       │   ├── markdown_parser.py    # markdown-it-py parser -> unified sections & ContentBlocks
│       │   ├── html_builder.py       # Reflowable HTML serialization & standalone export
│       │   └── translator/
│       │       ├── base.py           # BaseTranslator ABC, chunk batcher, retries, context builder
│       │       ├── context.py        # Bounded 3-tier per-file TranslationContext manager
│       │       ├── registry.py       # Provider discovery, async probe, factory
│       │       ├── google_free.py    # deep-translator GoogleTranslator
│       │       ├── gemini.py         # Google Gemini API backend
│       │       ├── openai_compat.py  # OpenAI / OpenAI-compatible API backend
│       │       ├── deepl.py          # DeepL API backend
│       │       └── ollama.py         # Local Ollama HTTP backend (uses config.toml endpoint/model)
│       └── api/
│           ├── documents.py          # Upload (PDF/MD), list, delete, page assets, raw source
│           ├── translate.py          # SSE translation stream, cached retrieval, context inspect/clear
│           └── providers.py          # List available backends & models
├── web/
│   ├── index.html                    # Main application layout
│   ├── css/
│   │   └── styles.css                # Responsive UI, Korean typography, dual-mode styles
│   └── js/
│       ├── app.js                    # App state, SSE consumer, view switcher, settings
│       ├── library.js                # Upload dropzone (PDF/MD) & document list sidebar
│       ├── viewer_sidebyside.js      # Side-by-side original (PDF or MD) + structured Korean HTML
│       └── viewer_overlay.js         # Layout-preserving PDF view & Clean Reader MD view
├── tests/
│   ├── conftest.py                   # Fixtures & synthetic PDF / Markdown generators
│   ├── test_storage.py
│   ├── test_pdf_parser.py
│   ├── test_markdown_parser.py
│   ├── test_translators.py
│   └── test_api.py
├── config.example.toml               # User-facing configuration template (Ollama, chunking, context)
├── pyproject.toml
├── .env.example
└── .gitignore
```

---

## 5. Detailed Component Design

### 5.1 Storage & Document Lifecycle (`services/storage.py`)

1. **Upload Destinations (`pdfs/` & `markdown/`)**:
   - Accepted formats: `.pdf` (validated for PDF magic bytes `%PDF-`, saved under `pdfs/`) and `.md` / `.markdown` (validated as UTF-8 text, saved under `markdown/`). Enforces maximum upload size (`max_upload_mb`, default `50 MB`).
   - Filenames are sanitized against path traversal (`Path(name).name`, stripping control characters). If a file with the same name already exists with a *different* SHA-256 hash, a numeric suffix (`report_2.pdf` / `guide_2.md`) is appended so existing files are never silently overwritten. If the exact same SHA-256 already exists, the existing document record is returned (deduplication).
2. **Document ID**:
   - `doc_id` is the first 12 hex characters of the file's SHA-256 digest (deterministic, URL-safe, collision-resistant for local libraries).
3. **Auto-Discovery & Reconciliation (`pdfs/` and `markdown/` as Source of Truth)**:
   - Listing documents (`GET /api/documents`) scans `pdfs/*.pdf` and `markdown/*.md` (and `*.markdown`) and treats those folders as the authoritative list of active documents:
     - **New manual file**: Lazily indexed into `data/<doc_id>/` (via `asyncio.to_thread` for PDFs).
     - **Renamed file (same SHA-256)**: Updates `metadata.json`'s `filename` while preserving existing extracted data, translations, and per-file translation context.
     - **Overwritten file (same filename, new SHA-256)**: Computes the new `doc_id` and indexes it; the old `data/<old_doc_id>/` is excluded from active listings.
     - **Deleted manual file**: Orphaned `data/<doc_id>/` folders whose source file is no longer in `pdfs/` or `markdown/` are omitted from listings.
     - **Duplicate manual copies (two filenames, identical SHA-256)**: Mapped to the canonical `doc_id` (first sorted filename) to avoid duplicate entries.
4. **Deletion**:
   - Deleting a document via UI (`DELETE /api/documents/{doc_id}`) removes its source file from `pdfs/` or `markdown/` and cleans up `data/<doc_id>/`.
5. **Atomic Cache Writes**:
   - All JSON writes (`metadata.json`, `extracted.json`, translation caches, and context files) write to a sibling `.tmp` file and replace via `os.replace()` so crashes or concurrent reads never observe partial/corrupted JSON.

### 5.2 PDF Extraction & Visual Pipeline (`services/pdf_parser.py`)

Using PyMuPDF (`fitz`), each page is analyzed into structured, position-aware units. All CPU-bound PyMuPDF parsing and rendering calls run inside `asyncio.to_thread(...)`, opening a fresh `fitz.Document` per worker call (since PyMuPDF document handles are not thread-safe) so FastAPI's asyncio event loop and active SSE streams remain responsive.

1. **Reading-Order Block Extraction**:
   - Extract text via `page.get_text("dict", sort=True)` in visual page coordinates (`page.rect`, automatically respecting `page.rotation != 0`) to obtain blocks, lines, spans, bounding boxes `(x0, y0, x1, y1)`, font sizes, font flags (bold/italic/monospace), and RGB colors.
   - **Multi-column handling**: Detect vertical whitespace gutters to sort columns left-to-right, top-to-bottom so two-column academic papers read naturally instead of interleaving across columns.
   - **Line merging & hyphenation repair**: Merge wrapped lines within the same paragraph and join end-of-line hyphens (`algo-\nrithm` -> `algorithm`) so translation quality isn't degraded by hard PDF line breaks.
   - **MVP style granularity**: Each block stores its dominant block-level `TextStyle` (rather than mixed inline span formatting) to keep layout and translation alignment robust.
2. **Semantic Classification**:
   - Compute the document's median body font size.
   - Classify each block as:
     - `heading` (level 1–3 based on font size ratio & bold weight)
     - `paragraph`
     - `list_item` (leading bullet/numbered pattern)
     - `code` (predominantly monospace font — preserved verbatim, optionally skipping translation)
     - `table` (detected via `page.find_tables()`, storing structured `table_rows[r][c]`, `table_has_header`, and per-cell `table_cells` with exact cell bounding boxes from PyMuPDF's `table.cells`; raw text blocks overlapping a table bbox are excluded to prevent duplicate rendering)
     - `image` (embedded images extracted to `data/<doc_id>/images/`, excluding tiny decorative icons/1px lines)
3. **Normalized Coordinates**:
   - Store both PDF point coordinates and normalized percentage coordinates (`x_pct`, `y_pct`, `w_pct`, `h_pct` in `[0, 100]`) relative to `page.rect` so frontend overlay positioning scales cleanly at any browser zoom level.
4. **Dual Page Image Generation (On-Demand, Cached & Locked)**:
   - Guarded by a per-`(doc_id, page_num, kind)` `asyncio.Lock` to prevent duplicate concurrent renders, and written atomically (`.tmp` + `os.replace`).
   - **Original Page (`orig_p{NNN}.png`)**: Rendered at configurable DPI (default `150 DPI`, ~2x CSS pixels) for crisp viewing in the Side-by-Side left pane.
   - **Clean Text-Stripped Background (`clean_p{NNN}.png`)**: Created on an in-memory copy of the PDF page by adding redaction annotations over all extracted text block bboxes **and all `table_cells` bboxes** with `fill=False` (note: in PyMuPDF, `fill=False` omits any fill box, whereas `fill=None` fills white) and calling `page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)`. This removes only the original text glyphs while preserving figures, table gridlines, borders, charts, and colored backgrounds intact.
   - *(Fallback)*: If a page contains scanned/rasterized text (zero extractable text blocks), flag `is_scanned: true` on that page so the UI displays a clear notice.

### 5.2b Markdown Extraction Pipeline (`services/markdown_parser.py`)

Using `markdown-it-py` (CommonMark + GFM tables), Markdown files are parsed into the exact same `PageData` / `ContentBlock` structure so SSE streaming, caching, per-file translation context, and HTML export work identically across PDFs and Markdown:

1. **Block Extraction**:
   - Headings (`#`–`######`) -> `kind="heading"` with `heading_level=1..6`
   - Paragraphs -> `kind="paragraph"` (preserving inline code spans/links safely as text or inline markup)
   - Lists (ordered/unordered) -> `kind="list_item"` (preserving nesting depth & list type)
   - Blockquotes (`>`) -> `kind="blockquote"`
   - Fenced & indented code blocks (` ```lang ... ``` `) -> `kind="code"`, `code_lang=lang`, `skip_translation=True` (never mangled by translation)
   - Display math blocks (`$$ ... $$`) -> `kind="code"`, `code_lang="math"`, `skip_translation=True`
   - GFM tables -> `kind="table"`, `table_rows`, `table_has_header=True`, `table_cells` (with `bbox=None`)
   - Images (`![alt](src)`) -> `kind="image"`, storing `image_path` (external URLs kept intact; relative local image paths inside `markdown/` copied/served safely as document assets) and alt text for optional caption translation.
2. **Logical Section Chunking (Virtual Pages)**:
   - Because Markdown files do not have fixed PDF page breaks, blocks are grouped into logical sections (`PageData` entries with `page_num=1..M`) splitting at `h1`/`h2` heading boundaries once a section exceeds ~`max_chunk_chars` (default `1,800` chars).
   - This keeps SSE progressive streaming responsive and aligns naturally with step-by-step LLM chunk translation.

### 5.3 Data Models (`models/document.py`)

```python
class BBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float
    # Normalized percentages [0..100] relative to page dimensions
    x_pct: float
    y_pct: float
    w_pct: float
    h_pct: float

class TextStyle(BaseModel):
    font_size: float
    is_bold: bool = False
    is_italic: bool = False
    is_monospace: bool = False
    color_hex: str = "#111111"
    align: Literal["left", "center", "right", "justify"] = "left"

class TableCell(BaseModel):
    id: str                         # e.g., "p1_b004_r0_c2"
    row: int
    col: int
    text: str = ""
    bbox: BBox | None = None        # Cell bbox for Layout-Preserving overlay alignment

class ContentBlock(BaseModel):
    id: str                         # e.g., "p1_b003"
    page_num: int                   # 1-indexed page (PDF) or logical section (Markdown)
    kind: Literal["heading", "paragraph", "list_item", "blockquote", "code", "table", "image"]
    bbox: BBox | None = None        # Present for PDF blocks; None for Markdown blocks
    text: str = ""                  # Source text (or image alt text)
    heading_level: int | None = None
    code_lang: str | None = None    # Optional fenced code language (Markdown)
    list_depth: int = 0             # Nesting depth for list items
    style: TextStyle | None = None
    table_rows: list[list[str]] | None = None
    table_has_header: bool = False
    table_cells: list[TableCell] | None = None
    image_path: str | None = None   # Relative asset URL or external URL
    skip_translation: bool = False  # True for pure code/math/numbers/images

class PageData(BaseModel):
    page_num: int
    width: float = 0.0              # PDF page width in points (0 for Markdown)
    height: float = 0.0             # PDF page height in points (0 for Markdown)
    title: str | None = None        # Optional section heading title (Markdown)
    is_scanned: bool = False
    blocks: list[ContentBlock]

class DocumentMetadata(BaseModel):
    doc_id: str
    doc_type: Literal["pdf", "markdown"] = "pdf"
    filename: str
    file_size: int
    page_count: int                 # Physical pages (PDF) or logical sections (Markdown)
    has_scanned_pages: bool = False
    created_at: str
    available_translations: list[str] = []  # e.g. ["google__default", "ollama__qwen2.5:7b"]
```

### 5.4 Pluggable Translation Engine (`services/translator/`)

#### Abstract Interface (`base.py`)
```python
class TranslationItem(BaseModel):
    id: str
    text: str
    kind: str  # heading, paragraph, table_cell, etc.

class ProviderStatus(BaseModel):
    provider_id: str
    display_name: str
    requires_api_key: bool
    available: bool
    status_message: str
    models: list[str]
    default_model: str

class TranslationResult(BaseModel):
    translations: dict[str, str]              # {item.id: translated_korean_text}
    new_glossary: dict[str, str] = {}         # Optional term pairs discovered by LLM
    summary_update: str | None = None         # Optional updated 2-3 sentence rolling summary

class BaseTranslator(ABC):
    provider_id: str
    display_name: str
    requires_api_key: bool
    supports_context: bool = False            # True for LLM backends (ollama, gemini, openai)

    @abstractmethod
    async def probe(self) -> ProviderStatus:
        """Asynchronously check availability and return selectable models (short timeout, e.g. 2s for Ollama)."""

    @abstractmethod
    async def translate_batch(
        self,
        items: list[TranslationItem],
        model: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ko",
        context: "TranslationContext | None" = None,
    ) -> TranslationResult:
        """Translate a chunk of items to Korean, optionally leveraging per-file TranslationContext."""
```

> **Packaging note**: All four provider SDKs (`deep-translator`, `google-genai`, `openai`, `deepl`) are lightweight pure-Python HTTP clients, so they are included as core dependencies in `pyproject.toml`. Adding an API key to `.env` or configuring Ollama in `config.toml` enables a provider immediately without reinstalling packages.

#### Supported Backends
| Provider ID | Implementation | Configuration | Notes |
|---|---|---|---|
| `google` | `deep-translator` (`GoogleTranslator`) | None required (zero-config default) | Runs via `asyncio.to_thread`; batches with sentinel separators and falls back per-item if split count mismatches. |
| `gemini` | `google-genai` SDK | `GEMINI_API_KEY`, default model `gemini-2.5-flash` | Uses structured JSON output (`response_mime_type="application/json"`) to preserve exact block-ID mapping and technical terminology. |
| `openai` | `openai` async client | `OPENAI_API_KEY`, optional `OPENAI_BASE_URL`, default `gpt-4o-mini` | Works with OpenAI and any OpenAI-compatible endpoint (vLLM, LM Studio, OpenRouter, etc.). |
| `deepl` | `deepl` SDK / `httpx` | `DEEPL_API_KEY` | Native batch array translation (`source_lang` auto, `target_lang="KO"`). |
| `ollama` | `httpx.AsyncClient` | `OLLAMA_BASE_URL` (default `http://127.0.0.1:11434`), auto-discovers installed models via `/api/tags` | Fully local & private; uses JSON mode prompt with graceful text-block fallback. |

#### Step-by-Step Chunking & Bounded 3-Tier Per-File Translation Context (`services/translator/context.py`)

Local LLMs (such as 7B–14B Ollama models) degrade in quality and JSON formatting when handed overly large inputs, yet translating chunks independently causes terminology drift, broken pronoun references (*"It"*, *"This method"*), and inconsistent Korean speech register (`~한다` vs. `~합니다`). At the same time, naively appending all prior text grows linearly ($O(N)$) and overflows the model's context window.

To solve both problems cleanly, each `(doc_id, provider, model)` maintains an isolated, **constant-size ($O(1)$, ~400–600 tokens)** `TranslationContext` persisted atomically in `data/<doc_id>/translations/<provider>__<model>.context.json`:

1. **Tier 1 — Rolling Document Summary (`summary`, max ~350 chars)**:
   - A concise 2–4 sentence Korean summary of the article's topic and what earlier sections established.
2. **Tier 2 — Per-File Glossary & Tone Lock (`glossary: dict[str, str]`, max `max_glossary_terms` = 40 + `tone`)**:
   - Tracks established domain terminology (`{"KV cache": "KV 캐시", "attention head": "어텐션 헤드"}`) and locks the Korean writing register (e.g., `"문어체(~한다/~이다)"`) so terminology and tone stay consistent across the entire file.
3. **Tier 3 — Sliding Tail Window (`recent_pairs`, last `context_tail_blocks` = 3 source→Korean pairs, max ~500 chars)**:
   - Deterministically maintained in Python with **zero extra LLM calls**.
   - Injected into the prompt inside a clearly fenced `READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE)` block so cross-chunk pronouns and split thoughts stay coherent without tricking small models into re-translating prior text.

**Configurable Modes (`config.toml` `[translation].context_mode`)**:
- `"full"` *(default)*: Uses all 3 tiers for LLM backends (`ollama`, `gemini`, `openai`), requesting optional `new_glossary` and `summary_update` JSON keys alongside `translations` with **graceful fallback** (if a small Ollama model omits metadata keys, the translation still succeeds and Tier 3 still maintains continuity).
- `"sliding"`: Uses only the deterministic Tier 3 Sliding Tail Window (ideal for very small 1B–3B local models).
- `"off"`: Translates each chunk independently without prior context.
- Non-LLM backends (`google`, `deepl`) set `supports_context = False` and ignore context cleanly.

**Per-File Context File (`data/<doc_id>/translations/<provider>__<model>.context.json`)**:
```json
{
  "doc_id": "a1b2c3d4e5f6",
  "provider": "ollama",
  "model": "qwen2.5:7b",
  "tone": "자연스러운 한국어 기술 문어체(~한다/~이다)",
  "summary": "이 문서는 KV 캐시 압축 기법을 제안하며 앞선 섹션에서는 배경과 문제 정의를 다루었다.",
  "glossary": {
    "KV cache": "KV 캐시",
    "quantization": "양자화"
  },
  "recent_pairs": [
    {"source": "We introduce a lightweight eviction policy.", "target": "우리는 경량 축출 정책을 소개한다."}
  ]
}
```
Clearing translations (`DELETE /api/documents/{doc_id}/translations`) also deletes the matching `.context.json` file so "Re-translate" starts from a clean slate.

#### Batching, Caching, Concurrency & Reliability
- **Step-by-step character-budget chunking**: Blocks on a page/section are grouped into batches of up to `max_chunk_chars` (default `1,800` chars, configurable in `config.toml`), so small Ollama models always stay comfortably inside their context budget (`num_ctx`).
- **Table cell translation**: Each non-empty `TableCell` uses its deterministic ID (`p1_b004_r0_c2`) and is translated within the same batch pipeline, keeping table layout intact.
- **Retry & backoff**: Exponential backoff on transient HTTP 429 / 5xx errors (up to 3 attempts), surfacing clear per-page error states to the UI rather than crashing the whole stream.
- **Skip optimization**: Blocks already in Korean (high Hangul character ratio > 60%), pure numbers/symbols, or `code`/math blocks are preserved without wasting translation calls (configurable via UI toggle).
- **Concurrency, Cancellation & Atomic Cache Persistence**:
  - A per-`(doc_id, provider, model)` `asyncio.Lock` serializes page translation writes so concurrent tabs or rapid re-triggers never corrupt cache/context files or duplicate LLM requests.
  - Before starting each page/chunk, the SSE generator checks `await request.is_disconnected()` so cancelling or switching documents stops API/Ollama calls immediately.
  - Cache & context files are written atomically (`.tmp` + `os.replace`) after each page/section completes. If translation stops at page 5 of 20, resuming starts immediately at page 6 with the persisted per-file context intact!
- **Page ordering (`start_page`)**: When `start_page=k` is passed, pages are translated in order `[k, k+1, ..., N, 1, ..., k-1]` so jumping to page 15 prioritizes page 15 immediately.

#### Translation Cache & SSE Payload Schemas
**Cache file (`data/<doc_id>/translations/<provider>__<model>.json`)**:
```json
{
  "doc_id": "a1b2c3d4e5f6",
  "provider": "gemini",
  "model": "gemini-2.5-flash",
  "updated_at": "2026-12-26T10:30:00Z",
  "completed_pages": [1, 2],
  "translations": {
    "p1_b001": "서론",
    "p1_b002": "이 논문은 ...",
    "p1_b004_r0_c0": "모델"
  }
}
```

**SSE Events (`GET /api/documents/{doc_id}/translate/stream`)**:
- `event: page_translated` — `{"page_num": 1, "from_cache": false, "translations": {"p1_b001": "..."}, "completed_count": 1, "total_pages": 12}`
- `event: progress` — `{"page_num": 2, "status": "translating", "completed_count": 1, "total_pages": 12}`
- `event: error` — `{"page_num": 2, "fatal": false, "message": "Rate limit exceeded (retrying or skipped)"}` (when `fatal: true`, the frontend closes the `EventSource`)
- `event: complete` — `{"completed_count": 12, "total_pages": 12}` (the frontend explicitly calls `eventSource.close()` to prevent browser auto-reconnect)

### 5.5 Dual-Mode Browser Rendering (`web/`)

#### Mode 1: Side-by-Side View (`viewer_sidebyside.js`)
- **Left Pane (Original Document)**:
  - **For PDFs**: Displays original page images (`orig_p{NNN}.png`) stacked vertically (lazy-loaded via `IntersectionObserver`) with a transparent SVG bounding-box overlay for interactive highlighting, plus a link to open/download the raw PDF (`/api/documents/{doc_id}/source`).
  - **For Markdown**: Renders the original structured Markdown blocks as clean semantic HTML grouped by logical sections, matching the right pane's block IDs for 1-to-1 hover and scroll sync.
- **Right Pane (Translated Korean HTML)**:
  - Clean, readable Korean web document rendered with semantic tags (`<h1>`–`<h6>`, `<p>`, `<ul>/<li>`, `<blockquote>`, `<table>`, `<pre><code>`, `<figure><img>`).
  - Uses crisp Korean web typography (`Pretendard` / `Noto Sans KR` / system Korean fallback stack) with adjustable font size.
- **Bidirectional Sync**:
  - Scrolling updates the active page/section indicator; optional synchronized scroll locks left/right alignment.
  - Hovering or clicking a translated paragraph highlights its corresponding bounding box (PDF) or source block (Markdown) on the left pane (and vice versa).

#### Auto-Translate Behavior
- To match the core user expectation (*"when it is rendered, the content of the pdf file are translated to Korean"*), selecting or uploading a PDF or Markdown document **automatically loads cached Korean translations or starts SSE streaming immediately** with the active provider/model.
- A toolbar toggle ("Auto-translate on open", default ON) lets users opt out when browsing large documents with paid API backends.

#### Mode 2: Layout-Preserving View (PDF) / Clean Reader View (Markdown) (`viewer_overlay.js`)
- **For PDFs (Layout-Preserving Overlay)**:
  - Each page renders a proportional container (`aspect-ratio: width / height`) with:
    1. **Base layer**: `clean_p{NNN}.png` (original graphics, images, table gridlines, borders, and colors with source text stripped).
    2. **Overlay layer**:
       - Text blocks (`heading`, `paragraph`, `list_item`, `code`): absolutely positioned `<div>` elements using normalized percentages (`left: x_pct%`, `top: y_pct%`, `width: w_pct%`, `min-height: h_pct%`).
       - Tables (`kind == "table"`): each `TableCell` with a `bbox` renders its translated Korean text directly inside its cell coordinates over the preserved PDF table gridlines (falling back to a styled, opaque HTML `<table>` sized to `table.bbox` if cell bboxes are unavailable).
    3. **Smart Korean Auto-Fit**:
       - Initial font size is scaled proportionally to the original PDF font size relative to rendered page height (`fontSize = orig_font_size * (renderedHeight / pdfHeight)`).
       - If translated Korean text overflows the block height, an auto-fit pass gently shrinks font size down to a readable floor (`>= 0.72x` original or `10px`) and adjusts line-height (`1.25`).
       - Hovering any block optionally shows a subtle tooltip with the original source text ("Show Original on Hover" toggle).
    4. **Zoom & Page Navigation**: Zoom controls (`75%`–`200%`, Fit Width) and quick page jump input.
- **For Markdown (Clean Reader View)**:
  - Displays a centered, readable single-column Korean article with preserved headings, syntax-styled code blocks, blockquotes, tables, and images.
  - Hovering any translated block shows the original Markdown text when "Show Original on Hover" is enabled.

#### Standalone Export / Print Support
- Users can export the translated Korean HTML (`GET /api/documents/{doc_id}/export/html?provider=...&model=...`) as a truly self-contained `.html` file with inline CSS and Base64-inlined extracted images (`data:image/png;base64,...`) so it renders offline even after the local server stops. Users can also trigger browser Print / Save as PDF directly from the toolbar.

---

## 6. REST & SSE API Specification

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Serves `web/index.html` |
| `GET` | `/api/providers` | Lists all translation backends, availability status, and selectable models |
| `GET` | `/api/documents` | Lists all PDFs in `pdfs/` and Markdown files in `markdown/` (auto-discovering newly added local files) |
| `POST` | `/api/documents` | Uploads a `.pdf` or `.md` file (`multipart/form-data`), saves to `pdfs/` or `markdown/`, parses structure, returns `DocumentMetadata` |
| `GET` | `/api/documents/{doc_id}` | Returns document metadata and extracted page/section block structure |
| `DELETE` | `/api/documents/{doc_id}` | Deletes source file from `pdfs/` or `markdown/` and cleans up `data/<doc_id>/` |
| `GET` | `/api/documents/{doc_id}/source` | Streams the raw original `.pdf` or `.md` file (with `/pdf` kept as a convenient alias for PDFs) |
| `GET` | `/api/documents/{doc_id}/pages/{page_num}/image?kind=orig\|clean` | (PDF only) Returns cached original or text-stripped page PNG (generated on demand) |
| `GET` | `/api/documents/{doc_id}/assets/{filename}` | Serves extracted embedded images/figures |
| `GET` | `/api/documents/{doc_id}/translate/stream` | Idempotent/resumable SSE endpoint (`provider`, `model`, `start_page`) that translates uncached pages/sections progressively using per-file `TranslationContext` and emits `page_translated`, `progress`, `error`, and `complete` events |
| `GET` | `/api/documents/{doc_id}/translations` | Fetches cached translation JSON (and per-file context summary/glossary) for a given `provider` & `model` |
| `DELETE` | `/api/documents/{doc_id}/translations` | Clears cached translations & per-file context for a given `provider` & `model` (called before "Re-translate" so `GET /translate/stream` remains safe against `EventSource` auto-reconnect) |
| `GET` | `/api/documents/{doc_id}/export/html` | Downloads a self-contained translated Korean HTML file (`provider`, `model` query params) with inline CSS and Base64-inlined images |

**Path & Parameter Validation**:
- `doc_id` is strictly validated against `^[a-f0-9]{12}$`.
- `page_num` is validated within `1 <= page_num <= page_count`.
- `/assets/{filename}` resolves the path and verifies `resolved.is_relative_to(images_dir)` before serving to prevent directory traversal.

---

## 7. Configuration (`config.toml` + `.env`)

Configuration uses a layered precedence model: **Built-in defaults < `config.toml` < `.env` / environment variables**.
Users edit `config.toml` (copied from `config.example.toml`, or auto-detected if present; custom path via `PDF2HTML_CONFIG=/path/to/config.toml`) for server, storage, Ollama endpoint/model, chunking, and context settings, while keeping cloud API secrets in `.env`:

```toml
# config.example.toml
[server]
host = "127.0.0.1"
port = 8000

[storage]
pdf_dir = "pdfs"
markdown_dir = "markdown"
data_dir = "data"
web_dir = "web"
max_upload_mb = 50
render_dpi = 150

[translation]
default_provider = "google"      # google | gemini | openai | deepl | ollama
target_language = "ko"
max_chunk_chars = 1800           # Step-by-step chunk size for LLM translation
context_mode = "full"            # full | sliding | off
context_tail_blocks = 3          # Sliding window of recent translated pairs
max_glossary_terms = 40          # Cap on per-file glossary size

[providers.ollama]
base_url = "http://127.0.0.1:11434"
model = "qwen2.5:7b"
timeout_seconds = 120
num_ctx = 4096

[providers.gemini]
model = "gemini-2.5-flash"

[providers.openai]
base_url = ""
model = "gpt-4o-mini"

[providers.deepl]
# Set DEEPL_API_KEY in .env
```

Optional `.env` overrides (primarily for API secrets, template in `.env.example`):

```dotenv
# Optional custom config file path
# PDF2HTML_CONFIG=config.toml

# Provider API Secrets
GEMINI_API_KEY=
OPENAI_API_KEY=
DEEPL_API_KEY=

# Optional environment overrides (take precedence over config.toml)
# OLLAMA_BASE_URL=http://127.0.0.1:11434
# OLLAMA_MODEL=qwen2.5:7b
```

---

## 8. Edge Cases, Risks & Mitigations

| Risk / Edge Case | Mitigation |
|---|---|
| **Scanned (image-only) PDFs** | Detect pages with zero extractable text (`is_scanned=True`), surface a clear banner in the UI, and leave a clean extension point in `pdf_parser.py` for optional OCR in a future phase. |
| **Multi-column PDFs (papers, magazines)** | Implement column-gutter detection in `pdf_parser.py` so blocks sort column-by-column rather than horizontally across columns. |
| **Korean text overflow in Overlay mode** | Apply proportional font scaling + bounded auto-fit shrinkage + clean hover popout if dense text still clips. |
| **Free Google Translate rate limits** | Add configurable concurrency limit (`Semaphore`), polite retry with backoff, page-level caching, and seamless switching to Gemini/OpenAI/DeepL/Ollama in the UI. |
| **Large PDFs (50–200 pages)** | Render page PNGs lazily on demand, stream translations page-by-page via SSE, support jumping to a page to prioritize its translation, and cache each page incrementally. |
| **PDFs containing Korean already** | Skip blocks whose text is already predominantly Hangul (`> 60%`) to avoid unnecessary API calls and translation artifacts. |
| **Security on local machine** | Bind to `127.0.0.1` by default, validate `doc_id` (`^[a-f0-9]{12}$`) and `Path.resolve().is_relative_to(...)` on all asset/PDF paths, sanitize uploaded filenames, and escape all extracted/translated text via `textContent` (frontend) and `html.escape()` (backend export) to prevent XSS from malicious PDF text. |

---

## 9. Future Extensions (Out of Scope for MVP)
- **OCR support** (`pytesseract` / `rapidocr` / Vision LLM) for scanned PDFs.
- **Glossary / Custom Terminology** dictionary per document (e.g., keeping specific English technical terms intact or mapped to preferred Korean translations).
- **Equation preservation** via LaTeX/MathJax detection for dense STEM papers.
- **Export translated PDF** (writing translated Korean text back into a downloadable PDF using embedded Noto Sans KR fonts via PyMuPDF).
