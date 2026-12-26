"""Safe structured Korean HTML serialization and self-contained standalone HTML export."""

from __future__ import annotations

import base64
import html
import mimetypes
import re
from pathlib import Path

from pdf2html.models.document import ContentBlock, ExtractedDocument, PageData
from pdf2html.services.translator.orchestrator import reconstruct_table_rows

_SAFE_HTTP_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_SAFE_LANG_RE = re.compile(r"[^A-Za-z0-9_+-]")


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _format_multiline_text(text: str) -> str:
    """HTML-escape text and preserve explicit newlines as <br>."""
    return _escape(text).replace("\n", "<br>\n")


def _resolve_image_src(
    image_path: str | None,
    *,
    doc_id: str,
    inline_images: bool,
    images_dir: Path | None,
) -> str | None:
    """Resolve an image block's `image_path` to a safe URL or Base64 data URI."""
    if not image_path:
        return None

    raw = image_path.strip()
    if not raw:
        return None

    # External HTTP(S) URLs are kept intact; reject javascript:, data:, file:, etc.
    if _SAFE_HTTP_URL_RE.match(raw):
        return raw
    if ":" in raw and not raw.startswith("/"):
        return None

    if inline_images and images_dir is not None:
        try:
            root = images_dir.resolve()
            candidate = (root / raw).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                mime, _ = mimetypes.guess_type(candidate.name)
                mime_type = mime or "image/png"
                encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
                return f"data:{mime_type};base64,{encoded}"
        except OSError:
            return None
        return None

    # Local asset endpoint URL for in-app rendering
    safe_name = Path(raw).name
    if not safe_name:
        return None
    return f"/api/documents/{doc_id}/assets/{html.escape(safe_name, quote=True)}"


def _render_table_block(
    block: ContentBlock,
    translations: dict[str, str],
) -> str:
    rows = reconstruct_table_rows(block, translations)
    if not rows:
        return ""

    parts: list[str] = [
        f'<div class="table-wrap" data-block-id="{_escape(block.id)}"><table>'
    ]
    start_body = 0
    if block.table_has_header and len(rows) >= 1:
        parts.append("<thead><tr>")
        for cell_text in rows[0]:
            parts.append(f"<th>{_format_multiline_text(cell_text)}</th>")
        parts.append("</tr></thead>")
        start_body = 1

    if start_body < len(rows):
        parts.append("<tbody>")
        for row in rows[start_body:]:
            parts.append("<tr>")
            for cell_text in row:
                parts.append(f"<td>{_format_multiline_text(cell_text)}</td>")
            parts.append("</tr>")
        parts.append("</tbody>")

    parts.append("</table></div>")
    return "".join(parts)


def _render_single_block(
    block: ContentBlock,
    translations: dict[str, str],
    *,
    doc_id: str,
    inline_images: bool,
    images_dir: Path | None,
) -> str:
    bid = _escape(block.id)

    if block.kind == "table":
        return _render_table_block(block, translations)

    if block.kind == "image":
        src = _resolve_image_src(
            block.image_path,
            doc_id=doc_id,
            inline_images=inline_images,
            images_dir=images_dir,
        )
        alt = _escape(translations.get(block.id, block.text) or "Figure")
        if not src:
            return (
                f'<figure class="doc-figure missing" data-block-id="{bid}">'
                f"<figcaption>{alt}</figcaption></figure>"
            )
        caption = (
            f"<figcaption>{_escape(translations.get(block.id, block.text))}</figcaption>"
            if block.text
            else ""
        )
        return (
            f'<figure class="doc-figure" data-block-id="{bid}">'
            f'<img src="{_escape(src)}" alt="{alt}" loading="lazy" />'
            f"{caption}</figure>"
        )

    if block.kind == "code":
        lang = _SAFE_LANG_RE.sub("", block.code_lang or "")
        cls_attr = f' class="language-{lang}"' if lang else ""
        # Code blocks are preserved verbatim without translation
        return (
            f'<pre class="doc-code" data-block-id="{bid}">'
            f"<code{cls_attr}>{_escape(block.text)}</code></pre>"
        )

    text = translations.get(block.id, block.text)

    if block.kind == "heading":
        level = max(1, min(6, block.heading_level or 2))
        return f'<h{level} class="doc-heading" data-block-id="{bid}">{_format_multiline_text(text)}</h{level}>'

    if block.kind == "blockquote":
        return f'<blockquote class="doc-quote" data-block-id="{bid}">{_format_multiline_text(text)}</blockquote>'

    # Default: paragraph
    return f'<p class="doc-paragraph" data-block-id="{bid}">{_format_multiline_text(text)}</p>'


def build_page_html(
    page: PageData,
    translations: dict[str, str],
    *,
    doc_id: str,
    inline_images: bool = False,
    images_dir: Path | None = None,
) -> str:
    """Render one PageData section/page into safe, semantic Korean HTML."""
    parts: list[str] = [
        f'<section class="doc-page" data-page="{page.page_num}">',
        f'<header class="page-marker">Page {page.page_num}</header>',
    ]

    if page.is_scanned:
        parts.append(
            '<div class="scanned-notice">'
            "이 페이지는 스캔된 이미지 페이지로 추출 가능한 텍스트가 없습니다."
            "</div>"
        )

    list_buffer: list[ContentBlock] = []

    def _flush_list() -> None:
        if not list_buffer:
            return
        parts.append('<ul class="doc-list">')
        for item in list_buffer:
            bid = _escape(item.id)
            text = translations.get(item.id, item.text)
            indent = min(item.list_depth, 4)
            style_attr = f' style="margin-left: {indent * 1.25}rem;"' if indent > 0 else ""
            parts.append(
                f'<li data-block-id="{bid}"{style_attr}>{_format_multiline_text(text)}</li>'
            )
        parts.append("</ul>")
        list_buffer.clear()

    for block in page.blocks:
        if block.kind == "list_item":
            list_buffer.append(block)
            continue
        _flush_list()
        rendered = _render_single_block(
            block,
            translations,
            doc_id=doc_id,
            inline_images=inline_images,
            images_dir=images_dir,
        )
        if rendered:
            parts.append(rendered)

    _flush_list()
    parts.append("</section>")
    return "\n".join(parts)


_STANDALONE_CSS = """\
:root {
  --bg: #f8fafc;
  --surface: #ffffff;
  --text: #1e293b;
  --muted: #64748b;
  --border: #e2e8f0;
  --accent: #2563eb;
  --code-bg: #0f172a;
  --code-fg: #e2e8f0;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 2rem 1rem 4rem;
  background: var(--bg);
  color: var(--text);
  font-family: "Pretendard", "Noto Sans KR", "Apple SD Gothic Neo", "Malgun Gothic", system-ui, sans-serif;
  line-height: 1.75;
  word-break: keep-all;
}
.container {
  max-width: 860px;
  margin: 0 auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 2.5rem 2.75rem;
  box-shadow: 0 4px 20px rgba(15, 23, 42, 0.05);
}
.doc-header {
  border-bottom: 2px solid var(--border);
  padding-bottom: 1rem;
  margin-bottom: 2rem;
}
.doc-header h1 {
  margin: 0 0 0.4rem;
  font-size: 1.65rem;
  line-height: 1.3;
}
.doc-meta {
  font-size: 0.875rem;
  color: var(--muted);
}
.doc-page {
  margin-bottom: 2.5rem;
}
.page-marker {
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
  border-bottom: 1px dashed var(--border);
  padding-bottom: 0.25rem;
  margin-bottom: 1.25rem;
}
.doc-heading {
  margin: 1.5rem 0 0.75rem;
  line-height: 1.35;
  color: #0f172a;
}
.doc-paragraph {
  margin: 0 0 1rem;
}
.doc-list {
  margin: 0 0 1rem;
  padding-left: 1.4rem;
}
.doc-list li {
  margin-bottom: 0.4rem;
}
.doc-quote {
  margin: 1rem 0;
  padding: 0.75rem 1.1rem;
  border-left: 4px solid var(--accent);
  background: #eff6ff;
  color: #1e3a8a;
  border-radius: 0 6px 6px 0;
}
.doc-code {
  margin: 1rem 0;
  padding: 1rem 1.2rem;
  background: var(--code-bg);
  color: var(--code-fg);
  border-radius: 8px;
  overflow-x: auto;
  font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
  font-size: 0.88rem;
  line-height: 1.55;
}
.table-wrap {
  margin: 1.25rem 0;
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.93rem;
}
th, td {
  border: 1px solid var(--border);
  padding: 0.55rem 0.75rem;
  text-align: left;
  vertical-align: top;
}
th {
  background: #f1f5f9;
  font-weight: 600;
}
.doc-figure {
  margin: 1.5rem 0;
  text-align: center;
}
.doc-figure img {
  max-width: 100%;
  height: auto;
  border-radius: 6px;
  border: 1px solid var(--border);
}
.doc-figure figcaption {
  margin-top: 0.5rem;
  font-size: 0.85rem;
  color: var(--muted);
}
.scanned-notice {
  padding: 0.85rem 1rem;
  margin-bottom: 1rem;
  background: #fef3c7;
  border: 1px solid #f59e0b;
  color: #92400e;
  border-radius: 8px;
  font-size: 0.9rem;
}
@media print {
  body { background: #ffffff; padding: 0; }
  .container { box-shadow: none; border: none; padding: 0; max-width: 100%; }
  .doc-page { page-break-after: auto; }
}
"""


def build_standalone_html(
    extracted: ExtractedDocument,
    translations: dict[str, str],
    *,
    images_dir: Path | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> str:
    """Build a truly self-contained standalone Korean HTML document with inline CSS & Base64 images."""
    meta = extracted.metadata
    title = _escape(meta.filename)
    provider_label = _escape(provider or "original")
    model_label = _escape(model or "default")

    sections = [
        build_page_html(
            page,
            translations,
            doc_id=meta.doc_id,
            inline_images=True,
            images_dir=images_dir,
        )
        for page in extracted.pages
    ]
    body_html = "\n".join(sections)

    return (
        "<!DOCTYPE html>\n"
        '<html lang="ko">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"  <title>{title} — Korean HTML</title>\n"
        f"  <style>\n{_STANDALONE_CSS}  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <main class="container">\n'
        '    <header class="doc-header">\n'
        f"      <h1>{title}</h1>\n"
        f'      <div class="doc-meta">Type: {_escape(meta.doc_type.upper())} &middot; '
        f"Pages/Sections: {meta.page_count} &middot; "
        f"Translator: {provider_label} ({model_label})</div>\n"
        "    </header>\n"
        f"{body_html}\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )
