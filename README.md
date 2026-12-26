# pdf2html — Local PDF & Markdown to Korean HTML Web Viewer

Local-first Python web application for uploading **PDF (`.pdf`)** and **Markdown (`.md`)** documents, extracting their structure and visual layout, translating their contents into Korean via pluggable translation backends with **bounded 3-tier per-file rolling context**, and rendering them directly in the browser with zero Node.js build step.

---

## Features

- **PDF & Markdown Support**: Upload `.pdf` files (saved under `pdfs/`) or `.md` / `.markdown` files (saved under `markdown/`), or drop files directly into either folder for automatic discovery.
- **Dual-Mode Browser Renderer**:
  - **Side-by-Side View**: Original PDF pages (with interactive SVG bounding-box overlays) or structured original Markdown on the left, paired with clean, structured Korean HTML on the right with bidirectional hover/click highlighting and synchronized scrolling.
  - **Layout-Preserving View (PDF) / Clean Reader (Markdown)**: For PDFs, renders text-stripped page backgrounds (`clean_pNNN.png`, preserving diagrams, charts, borders, and table gridlines) with Korean text and table cells overlaid in-place using smart Korean auto-fit. For Markdown, renders a clean single-column Korean article view.
- **Pluggable Translation Backends**:
  - `ollama` *(default)* — Fully local & private offline models via Ollama HTTP API (`/api/tags`, `/api/chat`)
  - `google` — Zero-config free Google Translate (`deep-translator`, works immediately with no API key)
  - `gemini` — Google Gemini structured JSON translation (`google-genai`)
  - `openai` — OpenAI or any OpenAI-compatible endpoint (vLLM, LM Studio, OpenRouter, etc.)
  - `anthropic` — Anthropic Claude structured JSON translation (`anthropic`)
  - `deepl` — DeepL batch translation (`deepl`)
- **Bounded 3-Tier Per-File Translation Context**: LLM backends (`ollama`, `gemini`, `openai`, `anthropic`) maintain a constant-size per-file memory (`summary`, `glossary` + Korean tone lock, and deterministic sliding tail window) so chunk-by-chunk translation preserves terminology, pronouns, and writing register across long documents.
- **Progressive SSE Streaming & Atomic Caching**: Pages/sections stream live into the UI as they finish, cache incrementally on disk, and resume automatically without re-translating completed pages.
- **Standalone HTML Export & Print**: Download a self-contained `.html` file with inline CSS and Base64-embedded images, or print / save as PDF directly from the browser.

---

## Installation

### Prerequisites
- **Python 3.11+**
- *(Recommended for default local translation)* [Ollama](https://ollama.com/) installed with at least one chat model pulled (e.g., `ollama pull qwen2.5:7b` or `ollama pull solar:10.7b`). If Ollama is not running, the UI automatically falls back to another available backend (such as `google` or any configured API provider).

### 1. Clone the repository

```bash
git clone https://github.com/aintahydra/pdfmd2htmlKR.git
cd pdfmd2htmlKR
```

### 2. Install dependencies

#### Option A: Using `uv` (Recommended)

```bash
uv sync
```

#### Option B: Using `python -m venv` + `pip`

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -e ".[dev]"
```

### 3. Configure (Optional)

```bash
cp config.example.toml config.toml   # customize Ollama model/endpoint, chunking, context
cp .env.example .env                 # add optional API keys (Gemini / OpenAI / Anthropic / DeepL)
```

---

## Running the Application

1. *(If using the default local Ollama backend)* Make sure Ollama is running and has a model pulled:
   ```bash
   ollama pull qwen2.5:7b
   ollama serve
   ```

2. Start the local web server:
   - **With `uv`**:
     ```bash
     uv run pdf2html
     ```
   - **With activated `venv`**:
     ```bash
     pdf2html
     # or: python -m pdf2html.main
     ```

3. Open **http://127.0.0.1:8000** in your browser.
   - Drag and drop `.pdf` or `.md` files onto the left sidebar (or copy files directly into `pdfs/` / `markdown/` and click refresh).
   - Switch freely between **Side-by-Side** and **Layout-Preserving / Clean Reader** modes without re-translating.

### CLI Options

```bash
pdf2html --host 127.0.0.1 --port 8000 --config config.toml
pdf2html --reload                    # auto-reload for development
```

---

## Configuration (`config.toml` + `.env`)

Configuration follows a layered precedence order:
**Built-in defaults < `config.toml` < `.env` / environment variables**.

1. **General & Ollama settings (`config.toml`)**: Copy `config.example.toml` to `config.toml` to tune:
   - `[server]`: `host`, `port`
   - `[storage]`: `pdf_dir`, `markdown_dir`, `data_dir`, `max_upload_mb`, `render_dpi`
   - `[translation]`: `default_provider`, `max_chunk_chars` (default `1800`), `context_mode` (`full` | `sliding` | `off`), `context_tail_blocks`, `max_glossary_terms`, `tone`
   - `[providers.ollama]`: `base_url` (default `http://127.0.0.1:11434`), `model` (e.g. `qwen2.5:7b`), `timeout_seconds`, `num_ctx`

2. **Optional Cloud API Keys (`.env`)**: Copy `.env.example` to `.env` and fill in only the providers you want to enable:
   ```dotenv
   GEMINI_API_KEY=
   OPENAI_API_KEY=
   ANTHROPIC_API_KEY=
   DEEPL_API_KEY=
   ```
   For OpenAI-compatible local servers (vLLM / LM Studio), you can also set `OPENAI_BASE_URL` in `.env` or `[providers.openai].base_url` in `config.toml`.

3. **Local Ollama Setup**:
   ```bash
   ollama pull qwen2.5:7b
   ollama serve
   ```
   `pdf2html` automatically discovers all installed Ollama models via `/api/tags` and lists them in the UI model dropdown.

---

## Directory Layout

```text
.
├── pdfs/                  # Uploaded & manually placed original PDF files
├── markdown/              # Uploaded & manually placed original Markdown (.md) files
├── data/                  # Derived cache: extracted.json, rendered PNGs, translations & context (gitignored)
├── web/                   # Zero-build vanilla HTML/CSS/ES-Module frontend
│   ├── index.html
│   ├── css/styles.css
│   └── js/                # app.js, library.js, viewer_sidebyside.js, viewer_overlay.js
├── src/pdf2html/          # FastAPI backend, parsers, HTML builder, pluggable translators
├── tests/                 # Unit & API integration tests
├── config.example.toml    # Configuration template
├── .env.example           # API secrets template
└── pyproject.toml
```

---

## Running Tests

```bash
uv run pytest -v
```

*(Or `pytest -v` inside an activated `python -m venv` environment.)*

See [design/design.md](design/design.md) and [design/implementation_plan.md](design/implementation_plan.md) for full architecture and design notes.
