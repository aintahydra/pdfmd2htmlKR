"""PDF structure extraction and on-demand page rendering powered by PyMuPDF."""

from __future__ import annotations

import asyncio
import os
import statistics
from pathlib import Path
from typing import Any, Literal

import pymupdf

from pdf2html.models.document import BBox, ContentBlock, PageData, TableCell, TextStyle
from pdf2html.services.text_utils import (
    is_list_item_text,
    repair_line_breaks,
    should_skip_translation,
)

# Per-output-path async locks to prevent duplicate concurrent renders
_RENDER_LOCKS: dict[str, asyncio.Lock] = {}

_MONO_FONT_HINTS = (
    "mono",
    "courier",
    "consolas",
    "menlo",
    "code",
    "inconsolata",
    "dejavusansmono",
    "liberationmono",
    "sourcecode",
    "ubuntu mono",
)
_BOLD_FONT_HINTS = ("bold", "black", "heavy", "demi", "semibold", "medi")
_ITALIC_FONT_HINTS = ("italic", "oblique", "slant")


def _get_render_lock(key: str) -> asyncio.Lock:
    lock = _RENDER_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _RENDER_LOCKS[key] = lock
    return lock


def _int_color_to_hex(color_int: int | None) -> str:
    if color_int is None:
        return "#111111"
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def _bbox_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Return fraction of bbox `a`'s area covered by bbox `b`."""
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max((a[2] - a[0]) * (a[3] - a[1]), 1e-6)
    return inter / area_a


def _extract_dominant_style(
    raw_block: dict[str, Any],
    page_w: float,
) -> tuple[TextStyle, list[str]]:
    """Compute dominant font size, weight, color, and merged lines from a PyMuPDF text block."""
    size_weights: dict[float, int] = {}
    color_weights: dict[int, int] = {}
    bold_chars = 0
    italic_chars = 0
    mono_chars = 0
    total_chars = 0
    lines_text: list[str] = []

    for line in raw_block.get("lines", []):
        span_texts: list[str] = []
        for span in line.get("spans", []):
            txt = span.get("text", "")
            if not txt:
                continue
            span_texts.append(txt)
            n = len(txt.strip())
            if n == 0:
                continue
            total_chars += n
            size = round(float(span.get("size", 11.0)), 1)
            size_weights[size] = size_weights.get(size, 0) + n

            color = int(span.get("color", 0))
            color_weights[color] = color_weights.get(color, 0) + n

            flags = int(span.get("flags", 0))
            font_name = str(span.get("font", "")).lower()

            if (flags & 16) or any(h in font_name for h in _BOLD_FONT_HINTS):
                bold_chars += n
            if (flags & 2) or any(h in font_name for h in _ITALIC_FONT_HINTS):
                italic_chars += n
            if (flags & 8) or any(h in font_name for h in _MONO_FONT_HINTS):
                mono_chars += n

        joined_line = "".join(span_texts).strip()
        if joined_line:
            lines_text.append(joined_line)

    dom_size = max(size_weights, key=lambda k: size_weights[k]) if size_weights else 11.0
    dom_color = max(color_weights, key=lambda k: color_weights[k]) if color_weights else 0

    denom = max(total_chars, 1)
    is_bold = (bold_chars / denom) >= 0.5
    is_italic = (italic_chars / denom) >= 0.5
    is_mono = (mono_chars / denom) >= 0.6

    bx0, _, bx1, _ = raw_block["bbox"]
    block_w = bx1 - bx0
    center_offset = abs(((bx0 + bx1) / 2.0) - (page_w / 2.0))
    align: Literal["left", "center", "right", "justify"] = "left"
    if len(lines_text) <= 2 and block_w < page_w * 0.75 and center_offset < page_w * 0.06:
        align = "center"

    style = TextStyle(
        font_size=dom_size,
        is_bold=is_bold,
        is_italic=is_italic,
        is_monospace=is_mono,
        color_hex=_int_color_to_hex(dom_color),
        align=align,
    )
    return style, lines_text


def _classify_text_block(
    text: str,
    style: TextStyle,
    median_body_size: float,
    line_count: int,
) -> tuple[Literal["heading", "paragraph", "list_item", "code"], int | None]:
    """Classify a text block as code, heading, list_item, or paragraph."""
    if style.is_monospace:
        return "code", None

    ratio = style.font_size / max(median_body_size, 1.0)
    short_title = len(text) <= 220 and line_count <= 3
    if short_title and not text.endswith((".", ";")) or (short_title and ratio >= 1.32):
        if ratio >= 1.55:
            return "heading", 1
        if ratio >= 1.28:
            return "heading", 2
        if ratio >= 1.15:
            return "heading", 3
        if style.is_bold and len(text) <= 90 and line_count <= 2 and not is_list_item_text(text):
            return "heading", 3

    if is_list_item_text(text):
        return "list_item", None

    return "paragraph", None


def _sort_blocks_reading_order(blocks: list[ContentBlock], page_w: float) -> list[ContentBlock]:
    """Sort blocks in reading order, handling two-column layouts cleanly.

    Detects whether a page has genuine left and right columns separated near the
    page center. If so, partitions the page horizontally by full-width blocks
    (titles, wide figures/tables) and reads left column top-to-bottom followed by
    right column top-to-bottom within each band.
    """
    if len(blocks) <= 1:
        return blocks

    mid = page_w / 2.0
    left_margin_limit = page_w * 0.54
    right_margin_start = page_w * 0.46

    def _bbox_tuple(b: ContentBlock) -> tuple[float, float, float, float]:
        assert b.bbox is not None
        return (b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)

    text_like = [b for b in blocks if b.bbox is not None and b.kind != "image"]
    left_count = sum(1 for b in text_like if _bbox_tuple(b)[2] <= left_margin_limit)
    right_count = sum(1 for b in text_like if _bbox_tuple(b)[0] >= right_margin_start)

    # Single-column layout: sort top-to-bottom, left-to-right
    if left_count < 2 or right_count < 2:
        return sorted(
            blocks,
            key=lambda b: (
                round(b.bbox.y0, 1) if b.bbox else 0.0,
                round(b.bbox.x0, 1) if b.bbox else 0.0,
            ),
        )

    # Two-column layout: identify full-width barriers that cross the center gutter
    full_width: list[ContentBlock] = []
    col_blocks: list[ContentBlock] = []
    for b in blocks:
        if b.bbox is None:
            full_width.append(b)
            continue
        x0, _, x1, _ = _bbox_tuple(b)
        crosses_center = x0 < mid - (page_w * 0.06) and x1 > mid + (page_w * 0.06)
        if crosses_center:
            full_width.append(b)
        else:
            col_blocks.append(b)

    full_width.sort(key=lambda b: (b.bbox.y0 if b.bbox else 0.0, b.bbox.x0 if b.bbox else 0.0))

    ordered: list[ContentBlock] = []
    remaining = list(col_blocks)

    def _emit_band(band: list[ContentBlock]) -> None:
        left_col = [b for b in band if b.bbox and ((b.bbox.x0 + b.bbox.x1) / 2.0) < mid]
        right_col = [b for b in band if b not in left_col]
        left_col.sort(key=lambda b: (b.bbox.y0 if b.bbox else 0.0, b.bbox.x0 if b.bbox else 0.0))
        right_col.sort(key=lambda b: (b.bbox.y0 if b.bbox else 0.0, b.bbox.x0 if b.bbox else 0.0))
        ordered.extend(left_col)
        ordered.extend(right_col)

    for barrier in full_width:
        by0 = barrier.bbox.y0 if barrier.bbox else 0.0
        above = [b for b in remaining if (b.bbox.y0 if b.bbox else 0.0) < by0]
        remaining = [b for b in remaining if b not in above]
        _emit_band(above)
        ordered.append(barrier)

    if remaining:
        _emit_band(remaining)

    return ordered


def _extract_tables_from_page(
    page: pymupdf.Page,
    page_num: int,
    page_w: float,
    page_h: float,
) -> tuple[list[ContentBlock], list[tuple[float, float, float, float]]]:
    """Extract structured tables with per-cell bounding boxes via PyMuPDF."""
    table_blocks: list[ContentBlock] = []
    table_bboxes: list[tuple[float, float, float, float]] = []

    try:
        finder = page.find_tables()
    except Exception:
        return table_blocks, table_bboxes

    for tab in getattr(finder, "tables", []):
        extracted_rows = tab.extract()
        if not extracted_rows:
            continue

        # Normalize cell values and drop completely empty rows / phantom empty columns
        raw_rows: list[list[str]] = [
            [(cell or "").strip() for cell in row] for row in extracted_rows
        ]
        tab_rows_objs = getattr(tab, "rows", None) or []

        # Keep row indices that have at least one non-empty cell
        kept_row_indices = [
            r_idx for r_idx, row in enumerate(raw_rows) if any(cell for cell in row)
        ]
        if not kept_row_indices:
            continue

        max_cols = max(len(raw_rows[r_idx]) for r_idx in kept_row_indices)
        kept_col_indices = [
            c_idx
            for c_idx in range(max_cols)
            if any(
                c_idx < len(raw_rows[r_idx]) and bool(raw_rows[r_idx][c_idx])
                for r_idx in kept_row_indices
            )
        ]
        if not kept_col_indices or (len(kept_row_indices) <= 1 and len(kept_col_indices) <= 1):
            continue

        norm_rows: list[list[str]] = []
        cells: list[TableCell] = []
        tx0, ty0, tx1, ty1 = tab.bbox
        table_bbox = BBox.from_coords(tx0, ty0, tx1, ty1, page_w, page_h)
        table_bboxes.append((tx0, ty0, tx1, ty1))

        for new_r, orig_r in enumerate(kept_row_indices):
            row_vals_out: list[str] = []
            row_cell_rects = (
                tab_rows_objs[orig_r].cells if orig_r < len(tab_rows_objs) else []
            )
            for new_c, orig_c in enumerate(kept_col_indices):
                cell_text = (
                    raw_rows[orig_r][orig_c] if orig_c < len(raw_rows[orig_r]) else ""
                )
                row_vals_out.append(cell_text)
                cell_bbox: BBox | None = None
                if orig_c < len(row_cell_rects) and row_cell_rects[orig_c] is not None:
                    cx0, cy0, cx1, cy1 = row_cell_rects[orig_c]
                    cell_bbox = BBox.from_coords(cx0, cy0, cx1, cy1, page_w, page_h)
                cells.append(
                    TableCell(
                        id=f"tmp_r{new_r}_c{new_c}",
                        row=new_r,
                        col=new_c,
                        text=cell_text,
                        bbox=cell_bbox,
                    )
                )
            norm_rows.append(row_vals_out)

        has_header = bool(getattr(tab, "header", None) and getattr(tab.header, "external", False) is False)
        if not has_header and len(norm_rows) >= 2:
            # Heuristic: first row with non-empty strings is usually a header
            has_header = all(bool(c) for c in norm_rows[0])

        table_blocks.append(
            ContentBlock(
                id="tmp_table",
                page_num=page_num,
                kind="table",
                bbox=table_bbox,
                table_rows=norm_rows,
                table_has_header=has_header,
                table_cells=cells,
                skip_translation=False,
            )
        )

    return table_blocks, table_bboxes


def _extract_images_from_page(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    page_num: int,
    page_w: float,
    page_h: float,
    images_dir: Path,
) -> tuple[list[ContentBlock], float]:
    """Extract embedded figures/images to images_dir and return image blocks + max coverage."""
    image_blocks: list[ContentBlock] = []
    max_coverage = 0.0
    page_area = max(page_w * page_h, 1.0)

    seen_keys: set[tuple[int, int, int, int, int]] = set()
    img_counter = 0

    for img_info in page.get_images(full=True):
        xref = int(img_info[0])
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            continue

        for rect in rects:
            if rect.width < 24 or rect.height < 24:
                continue

            dedup_key = (
                xref,
                int(round(rect.x0)),
                int(round(rect.y0)),
                int(round(rect.x1)),
                int(round(rect.y1)),
            )
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            coverage = (rect.width * rect.height) / page_area
            max_coverage = max(max_coverage, coverage)

            filename = f"img_p{page_num:03d}_{img_counter:02d}.png"
            out_path = images_dir / filename
            img_counter += 1

            try:
                images_dir.mkdir(parents=True, exist_ok=True)
                pix = pymupdf.Pixmap(doc, xref)
                if pix.n - pix.alpha > 3:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                tmp_path = out_path.with_suffix(".png.tmp")
                pix.save(str(tmp_path), output="png")
                os.replace(tmp_path, out_path)
            except Exception:
                continue

            image_blocks.append(
                ContentBlock(
                    id="tmp_img",
                    page_num=page_num,
                    kind="image",
                    bbox=BBox.from_coords(
                        rect.x0, rect.y0, rect.x1, rect.y1, page_w, page_h
                    ),
                    image_path=filename,
                    skip_translation=True,
                )
            )

    return image_blocks, max_coverage


def _compute_median_font_size(doc: pymupdf.Document) -> float:
    """Estimate document body font size using character-weighted median across pages."""
    sizes: list[float] = []
    # Sample up to first 25 pages for speed on large PDFs
    sample_pages = min(len(doc), 25)
    for idx in range(sample_pages):
        page = doc[idx]
        text_dict = page.get_text("dict")
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    txt = span.get("text", "").strip()
                    if len(txt) >= 3:
                        sizes.append(round(float(span.get("size", 11.0)), 1))
    if not sizes:
        return 11.0
    return float(statistics.median(sizes))


def parse_pdf_sync(pdf_path: Path, images_dir: Path) -> list[PageData]:
    """Synchronously parse a PDF into structured PageData (safe for asyncio.to_thread)."""
    pages: list[PageData] = []
    with pymupdf.open(pdf_path) as doc:
        median_body_size = _compute_median_font_size(doc)

        for idx in range(len(doc)):
            page = doc[idx]
            page_num = idx + 1
            page_w = float(page.rect.width)
            page_h = float(page.rect.height)

            table_blocks, table_bboxes = _extract_tables_from_page(
                page, page_num, page_w, page_h
            )
            image_blocks, max_img_coverage = _extract_images_from_page(
                doc, page, page_num, page_w, page_h, images_dir
            )

            text_blocks: list[ContentBlock] = []
            text_dict = page.get_text("dict", sort=True)
            for raw_block in text_dict.get("blocks", []):
                if raw_block.get("type") != 0:
                    continue
                bx0, by0, bx1, by1 = raw_block["bbox"]
                if bx1 <= bx0 or by1 <= by0:
                    continue

                # Suppress raw text blocks already captured inside a detected table
                if any(
                    _bbox_overlap_ratio((bx0, by0, bx1, by1), tb) >= 0.5
                    for tb in table_bboxes
                ):
                    continue

                style, lines_text = _extract_dominant_style(raw_block, page_w)
                merged_text = repair_line_breaks(lines_text)
                if not merged_text:
                    continue

                kind, heading_level = _classify_text_block(
                    merged_text, style, median_body_size, len(lines_text)
                )
                skip = should_skip_translation(merged_text, kind)
                text_blocks.append(
                    ContentBlock(
                        id="tmp_text",
                        page_num=page_num,
                        kind=kind,
                        bbox=BBox.from_coords(bx0, by0, bx1, by1, page_w, page_h),
                        text=merged_text,
                        heading_level=heading_level,
                        style=style,
                        skip_translation=skip,
                    )
                )

            combined = _sort_blocks_reading_order(
                text_blocks + table_blocks + image_blocks, page_w
            )

            # Assign final deterministic reading-order IDs
            for b_idx, block in enumerate(combined):
                block_id = f"p{page_num}_b{b_idx:03d}"
                block.id = block_id
                if block.table_cells:
                    for cell in block.table_cells:
                        cell.id = f"{block_id}_r{cell.row}_c{cell.col}"

            has_text = bool(text_blocks or table_blocks)
            is_scanned = (not has_text) and (
                max_img_coverage >= 0.35 or len(image_blocks) > 0
            )

            pages.append(
                PageData(
                    page_num=page_num,
                    width=round(page_w, 2),
                    height=round(page_h, 2),
                    is_scanned=is_scanned,
                    blocks=combined,
                )
            )

    return pages


async def parse_pdf(pdf_path: Path, images_dir: Path) -> list[PageData]:
    """Parse a PDF asynchronously without blocking the FastAPI event loop."""
    return await asyncio.to_thread(parse_pdf_sync, pdf_path, images_dir)


def _collect_redaction_rects(
    page: pymupdf.Page,
    page_data: PageData | None,
) -> list[pymupdf.Rect]:
    """Build bounding rectangles to strip text glyphs while keeping graphics/tables intact."""
    rects: list[pymupdf.Rect] = []
    if page_data is not None:
        for block in page_data.blocks:
            if block.kind == "image":
                continue
            if block.kind == "table":
                cell_rects_added = False
                if block.table_cells:
                    for cell in block.table_cells:
                        if cell.bbox is not None and cell.text.strip():
                            # Slight inset preserves thin table gridlines
                            inset = 0.5
                            r = pymupdf.Rect(
                                cell.bbox.x0 + inset,
                                cell.bbox.y0 + inset,
                                max(cell.bbox.x0 + inset + 0.5, cell.bbox.x1 - inset),
                                max(cell.bbox.y0 + inset + 0.5, cell.bbox.y1 - inset),
                            )
                            rects.append(r)
                            cell_rects_added = True
                if not cell_rects_added and block.bbox is not None:
                    rects.append(
                        pymupdf.Rect(
                            block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1
                        )
                    )
            elif block.bbox is not None:
                rects.append(
                    pymupdf.Rect(
                        block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1
                    )
                )
        return rects

    # Fallback if page_data was not supplied: redact all detected text blocks
    for raw in page.get_text("blocks"):
        if len(raw) >= 7 and raw[6] == 0:
            rects.append(pymupdf.Rect(raw[0], raw[1], raw[2], raw[3]))
    return rects


def render_page_image_sync(
    pdf_path: Path,
    page_num: int,
    kind: Literal["orig", "clean"],
    output_path: Path,
    dpi: int = 150,
    page_data: PageData | None = None,
) -> Path:
    """Render a PDF page to PNG (original or text-stripped clean background)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(pdf_path) as doc:
        if page_num < 1 or page_num > len(doc):
            raise ValueError(f"Invalid page_num {page_num} for {len(doc)}-page PDF")
        page = doc[page_num - 1]

        if kind == "clean":
            for rect in _collect_redaction_rects(page, page_data):
                # fill=False strips text glyphs without drawing a white box over shapes/backgrounds
                page.add_redact_annot(rect, fill=False)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            )

        pix = page.get_pixmap(dpi=dpi)
        tmp_path = output_path.with_suffix(".png.tmp")
        pix.save(str(tmp_path), output="png")
        os.replace(tmp_path, output_path)

    return output_path


async def render_page_image(
    pdf_path: Path,
    page_num: int,
    kind: Literal["orig", "clean"],
    output_path: Path,
    dpi: int = 150,
    page_data: PageData | None = None,
) -> Path:
    """Render and cache a PDF page PNG asynchronously with per-file locking."""
    if output_path.is_file():
        return output_path

    lock = _get_render_lock(str(output_path.resolve()))
    async with lock:
        if output_path.is_file():
            return output_path
        return await asyncio.to_thread(
            render_page_image_sync,
            pdf_path,
            page_num,
            kind,
            output_path,
            dpi,
            page_data,
        )
