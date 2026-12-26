"""Unit tests for PyMuPDF PDF structure extraction and clean page rendering."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from pdf2html.services.pdf_parser import parse_pdf, render_page_image
from tests.conftest import build_rich_sample_pdf


async def test_parse_rich_pdf_structure(tmp_path: Path) -> None:
    pdf_path = build_rich_sample_pdf(tmp_path / "sample.pdf")
    images_dir = tmp_path / "images"

    pages = await parse_pdf(pdf_path, images_dir)
    assert len(pages) == 4

    # --- Page 1 checks ---
    p1 = pages[0]
    assert p1.page_num == 1
    assert p1.is_scanned is False

    headings = [b for b in p1.blocks if b.kind == "heading"]
    assert any("Transformer Architecture Overview" in h.text for h in headings)
    assert headings[0].heading_level == 1

    # Hyphenation repair: "algo-\nrithm" -> "algorithm"
    paragraphs = [b for b in p1.blocks if b.kind == "paragraph"]
    assert any("efficient algorithm for parallel" in p.text for p in paragraphs)

    # List item
    lists = [b for b in p1.blocks if b.kind == "list_item"]
    assert any("long-range attention" in li.text for li in lists)

    # Monospace code block skipped for translation
    codes = [b for b in p1.blocks if b.kind == "code"]
    assert len(codes) >= 1
    assert codes[0].skip_translation is True
    assert "attention" in codes[0].text

    # Table with cell bboxes & no duplicated raw table text
    tables = [b for b in p1.blocks if b.kind == "table"]
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.table_rows == [["Model", "Accuracy"], ["Baseline", "92.4%"]]
    assert tbl.table_cells is not None
    assert len(tbl.table_cells) == 4
    assert all(cell.bbox is not None for cell in tbl.table_cells)
    assert tbl.table_cells[0].id == f"{tbl.id}_r0_c0"
    # Raw paragraphs should not duplicate table cells
    assert not any(b.text.strip() in {"Model", "Accuracy", "Baseline"} for b in paragraphs)

    # Embedded image extracted to disk
    images = [b for b in p1.blocks if b.kind == "image"]
    assert len(images) == 1
    assert images[0].image_path is not None
    assert (images_dir / images[0].image_path).is_file()

    # --- Page 2: Two-column reading order ---
    p2 = pages[1]
    p2_texts = [b.text for b in p2.blocks if b.text]
    header_idx = next(i for i, t in enumerate(p2_texts) if "Full Width Section Header" in t)
    left1_idx = next(i for i, t in enumerate(p2_texts) if "Left column first" in t)
    left2_idx = next(i for i, t in enumerate(p2_texts) if "Left column second" in t)
    right1_idx = next(i for i, t in enumerate(p2_texts) if "Right column first" in t)
    right2_idx = next(i for i, t in enumerate(p2_texts) if "Right column second" in t)
    assert header_idx < left1_idx < left2_idx < right1_idx < right2_idx

    # --- Page 3: Rotated 90 degrees ---
    p3 = pages[2]
    assert p3.width > p3.height  # landscape visual rect
    assert any("Rotated Landscape Page Content" in b.text for b in p3.blocks)
    for block in p3.blocks:
        assert block.bbox is not None
        assert 0.0 <= block.bbox.x_pct <= 100.0
        assert 0.0 <= block.bbox.y_pct <= 100.0

    # --- Page 4: Scanned image-only page ---
    p4 = pages[3]
    assert p4.is_scanned is True


async def test_clean_background_strips_text_and_preserves_shapes_and_images(tmp_path: Path) -> None:
    pdf_path = build_rich_sample_pdf(tmp_path / "sample.pdf")
    images_dir = tmp_path / "images"
    pages = await parse_pdf(pdf_path, images_dir)
    p1 = pages[0]

    orig_png = await render_page_image(
        pdf_path, page_num=1, kind="orig", output_path=tmp_path / "orig_p001.png", dpi=100, page_data=p1
    )
    clean_png = await render_page_image(
        pdf_path, page_num=1, kind="clean", output_path=tmp_path / "clean_p001.png", dpi=100, page_data=p1
    )
    assert orig_png.is_file()
    assert clean_png.is_file()

    orig_pix = pymupdf.Pixmap(str(orig_png))
    clean_pix = pymupdf.Pixmap(str(clean_png))
    assert orig_pix.width == clean_pix.width
    assert orig_pix.height == clean_pix.height

    scale = 100.0 / 72.0

    # 1. Inside the yellow banner where black heading text was drawn:
    #    - orig_pix must contain dark text pixels (r < 80, g < 80, b < 80)
    #    - clean_pix must have NO dark text pixels AND preserve the yellow banner (r > 230, g > 210, b < 170)
    bx0, by0, bx1, by1 = int(60 * scale), int(48 * scale), int(350 * scale), int(82 * scale)
    orig_dark = 0
    clean_dark = 0
    clean_yellow = 0
    for y in range(by0, by1, 2):
        for x in range(bx0, bx1, 2):
            r1, g1, b1 = orig_pix.pixel(x, y)[:3]
            r2, g2, b2 = clean_pix.pixel(x, y)[:3]
            if r1 < 80 and g1 < 80 and b1 < 80:
                orig_dark += 1
            if r2 < 80 and g2 < 80 and b2 < 80:
                clean_dark += 1
            if r2 > 230 and g2 > 210 and b2 < 175:
                clean_yellow += 1

    assert orig_dark > 20, "Expected heading text pixels in original page"
    assert clean_dark == 0, "Expected heading text pixels to be stripped in clean background"
    assert clean_yellow > 100, "Expected yellow banner background behind text to be preserved"

    # 2. Embedded green image (50..200, 360..460) must remain intact in clean_pix
    cx, cy = int(125 * scale), int(410 * scale)
    r_img, g_img, b_img = clean_pix.pixel(cx, cy)[:3]
    assert g_img > 130 and r_img < 60, f"Expected preserved green image, got {(r_img, g_img, b_img)}"
