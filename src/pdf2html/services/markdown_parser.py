"""Markdown structure extraction and logical sectioning powered by markdown-it-py."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Literal

from markdown_it import MarkdownIt
from markdown_it.token import Token

from pdf2html.models.document import ContentBlock, PageData, TableCell
from pdf2html.services.text_utils import should_skip_translation

_DISPLAY_MATH_RE = re.compile(r"^\s*\$\$([\s\S]+?)\$\$\s*$")
_EXTERNAL_URL_RE = re.compile(r"^(?:https?://|data:)", re.IGNORECASE)


def _render_inline_text(token: Token) -> str:
    """Extract clean readable text from a markdown-it inline token."""
    children = token.children or []
    if not children:
        return token.content.strip()

    parts: list[str] = []
    for child in children:
        if child.type in ("text", "code_inline"):
            parts.append(f"`{child.content}`" if child.type == "code_inline" else child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
        elif child.type == "image":
            alt = child.content or _render_inline_text(child)
            if alt:
                parts.append(alt)
        elif child.type == "html_inline":
            parts.append(child.content)
    return re.sub(r"[ \t]{2,}", " ", "".join(parts)).strip()


def _extract_standalone_image(token: Token) -> tuple[str, str] | None:
    """Return (src, alt) if an inline token consists solely of a single image."""
    children = [
        c for c in (token.children or []) if not (c.type == "text" and not c.content.strip())
    ]
    if len(children) == 1 and children[0].type == "image":
        img = children[0]
        src = str(img.attrGet("src") or "").strip()
        alt = (img.content or _render_inline_text(img)).strip()
        if src:
            return src, alt
    return None


def _resolve_markdown_image(
    src: str,
    source_path: Path | None,
    markdown_root: Path | None,
    images_dir: Path,
) -> str:
    """Keep external URLs intact; safely copy local relative images into images_dir."""
    if _EXTERNAL_URL_RE.match(src):
        return src
    if source_path is None or markdown_root is None:
        return src

    try:
        candidate = (source_path.parent / src).resolve()
        root_resolved = markdown_root.resolve()
        if not candidate.is_relative_to(root_resolved) or not candidate.is_file():
            return src
    except OSError:
        return src

    images_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(candidate.read_bytes()).hexdigest()[:10]
    ext = candidate.suffix.lower() or ".png"
    asset_name = f"md_img_{digest}{ext}"
    target = images_dir / asset_name
    if not target.is_file():
        tmp = target.with_suffix(ext + ".tmp")
        shutil.copy2(candidate, tmp)
        os.replace(tmp, target)
    return asset_name


def _parse_tokens_to_blocks(
    tokens: list[Token],
    source_path: Path | None,
    markdown_root: Path | None,
    images_dir: Path,
) -> list[ContentBlock]:
    """Walk markdown-it token stream and construct flat ContentBlock entries."""
    blocks: list[ContentBlock] = []
    i = 0
    n = len(tokens)
    blockquote_depth = 0
    list_depth = 0

    while i < n:
        tok = tokens[i]

        if tok.type == "blockquote_open":
            blockquote_depth += 1
            i += 1
            continue
        if tok.type == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
            i += 1
            continue

        if tok.type in ("bullet_list_open", "ordered_list_open"):
            list_depth += 1
            i += 1
            continue
        if tok.type in ("bullet_list_close", "ordered_list_close"):
            list_depth = max(0, list_depth - 1)
            i += 1
            continue

        if tok.type == "heading_open":
            level = int(tok.tag[1]) if len(tok.tag) == 2 and tok.tag[1].isdigit() else 1
            text = ""
            if i + 1 < n and tokens[i + 1].type == "inline":
                text = _render_inline_text(tokens[i + 1])
            if text:
                blocks.append(
                    ContentBlock(
                        id="tmp",
                        page_num=1,
                        kind="heading",
                        text=text,
                        heading_level=max(1, min(6, level)),
                        skip_translation=should_skip_translation(text, "heading"),
                    )
                )
            i += 3  # heading_open, inline, heading_close
            continue

        if tok.type in ("fence", "code_block"):
            code_text = tok.content.rstrip("\n")
            info = tok.info.strip() if tok.info else ""
            code_lang = info.split()[0] if info else None
            if code_text:
                blocks.append(
                    ContentBlock(
                        id="tmp",
                        page_num=1,
                        kind="code",
                        text=code_text,
                        code_lang=code_lang,
                        skip_translation=True,
                    )
                )
            i += 1
            continue

        if tok.type == "table_open":
            rows: list[list[str]] = []
            has_header = False
            i += 1
            current_row: list[str] | None = None
            in_thead = False
            while i < n and tokens[i].type != "table_close":
                tt = tokens[i].type
                if tt == "thead_open":
                    in_thead = True
                    has_header = True
                elif tt == "thead_close":
                    in_thead = False
                elif tt == "tr_open":
                    current_row = []
                elif tt == "tr_close":
                    if current_row is not None:
                        rows.append(current_row)
                    current_row = None
                elif tt in ("th_open", "td_open"):
                    if i + 1 < n and tokens[i + 1].type == "inline":
                        cell_txt = _render_inline_text(tokens[i + 1])
                    else:
                        cell_txt = ""
                    if current_row is not None:
                        current_row.append(cell_txt)
                    if in_thead:
                        has_header = True
                i += 1
            i += 1  # consume table_close

            if rows:
                cells = [
                    TableCell(id=f"tmp_r{r}_c{c}", row=r, col=c, text=val, bbox=None)
                    for r, row in enumerate(rows)
                    for c, val in enumerate(row)
                ]
                blocks.append(
                    ContentBlock(
                        id="tmp",
                        page_num=1,
                        kind="table",
                        table_rows=rows,
                        table_has_header=has_header,
                        table_cells=cells,
                        skip_translation=False,
                    )
                )
            continue

        if tok.type == "paragraph_open":
            inline_tok = tokens[i + 1] if (i + 1 < n and tokens[i + 1].type == "inline") else None
            if inline_tok is not None:
                standalone_img = _extract_standalone_image(inline_tok)
                if standalone_img is not None:
                    src, alt = standalone_img
                    resolved_src = _resolve_markdown_image(
                        src, source_path, markdown_root, images_dir
                    )
                    blocks.append(
                        ContentBlock(
                            id="tmp",
                            page_num=1,
                            kind="image",
                            text=alt,
                            image_path=resolved_src,
                            skip_translation=not bool(alt) or should_skip_translation(alt, "paragraph"),
                        )
                    )
                else:
                    text = _render_inline_text(inline_tok)
                    if text:
                        if _DISPLAY_MATH_RE.match(text):
                            blocks.append(
                                ContentBlock(
                                    id="tmp",
                                    page_num=1,
                                    kind="code",
                                    text=text,
                                    code_lang="math",
                                    skip_translation=True,
                                )
                            )
                        else:
                            kind: Literal["paragraph", "list_item", "blockquote"] = "paragraph"
                            depth = 0
                            if list_depth > 0:
                                kind = "list_item"
                                depth = list_depth - 1
                            elif blockquote_depth > 0:
                                kind = "blockquote"
                            blocks.append(
                                ContentBlock(
                                    id="tmp",
                                    page_num=1,
                                    kind=kind,
                                    text=text,
                                    list_depth=depth,
                                    skip_translation=should_skip_translation(text, kind),
                                )
                            )
            i += 3  # paragraph_open, inline, paragraph_close
            continue

        i += 1

    return blocks


def _block_char_weight(block: ContentBlock) -> int:
    if block.kind == "table" and block.table_rows:
        return sum(len(cell) for row in block.table_rows for cell in row)
    return len(block.text)


def _group_blocks_into_sections(
    blocks: list[ContentBlock],
    max_chunk_chars: int = 1800,
) -> list[PageData]:
    """Split flat Markdown blocks into logical virtual sections for SSE streaming."""
    if not blocks:
        return [PageData(page_num=1, title="Section 1", blocks=[])]

    sections: list[list[ContentBlock]] = []
    current: list[ContentBlock] = []
    current_chars = 0
    heading_split_floor = max(300, int(max_chunk_chars * 0.35))

    for block in blocks:
        w = _block_char_weight(block)
        is_major_heading = block.kind == "heading" and (block.heading_level or 6) <= 2

        should_split = False
        if current:
            if is_major_heading and current_chars >= heading_split_floor:
                should_split = True
            elif (current_chars + w) > max_chunk_chars:
                should_split = True

        if should_split:
            sections.append(current)
            current = []
            current_chars = 0

        current.append(block)
        current_chars += w

    if current:
        sections.append(current)

    pages: list[PageData] = []
    for s_idx, sec_blocks in enumerate(sections):
        page_num = s_idx + 1
        title: str | None = None
        for b_idx, block in enumerate(sec_blocks):
            block.page_num = page_num
            block_id = f"p{page_num}_b{b_idx:03d}"
            block.id = block_id
            if block.table_cells:
                for cell in block.table_cells:
                    cell.id = f"{block_id}_r{cell.row}_c{cell.col}"
            if title is None and block.kind == "heading" and block.text:
                title = block.text

        pages.append(
            PageData(
                page_num=page_num,
                width=0.0,
                height=0.0,
                title=title or f"Section {page_num}",
                is_scanned=False,
                blocks=sec_blocks,
            )
        )

    return pages


def parse_markdown_text(
    content: str,
    images_dir: Path,
    max_chunk_chars: int = 1800,
    source_path: Path | None = None,
    markdown_root: Path | None = None,
) -> list[PageData]:
    """Parse raw Markdown text into sectioned PageData."""
    md = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    tokens = md.parse(content)
    blocks = _parse_tokens_to_blocks(tokens, source_path, markdown_root, images_dir)
    return _group_blocks_into_sections(blocks, max_chunk_chars=max_chunk_chars)


def parse_markdown_sync(
    md_path: Path,
    images_dir: Path,
    max_chunk_chars: int = 1800,
    markdown_root: Path | None = None,
) -> list[PageData]:
    """Read and parse a Markdown file from disk."""
    content = md_path.read_text(encoding="utf-8")
    return parse_markdown_text(
        content=content,
        images_dir=images_dir,
        max_chunk_chars=max_chunk_chars,
        source_path=md_path,
        markdown_root=markdown_root or md_path.parent,
    )


async def parse_markdown(
    md_path: Path,
    images_dir: Path,
    max_chunk_chars: int = 1800,
    markdown_root: Path | None = None,
) -> list[PageData]:
    """Asynchronously parse a Markdown file."""
    return await asyncio.to_thread(
        parse_markdown_sync,
        md_path,
        images_dir,
        max_chunk_chars,
        markdown_root,
    )
