# pdf2html

Local web application for uploading PDF (`.pdf`) and Markdown (`.md`) files, translating their contents into Korean using pluggable backends (Google Translate, Gemini, OpenAI, DeepL, or local Ollama with per-file rolling context), and rendering them directly in the browser.

## Quick Start

### Using `uv` (recommended)
```bash
uv sync
cp config.example.toml config.toml  # optional: configure Ollama endpoint/model
uv run pdf2html
```

### Using `python -m venv`
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pdf2html
```

See `design/design.md` and `design/implementation_plan.md` for architecture details.
