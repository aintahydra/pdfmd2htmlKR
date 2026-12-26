"""Shared pytest fixtures and synthetic PDF / Markdown generators."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from pdf2html.config import Settings
from pdf2html.services.storage import StorageService


def make_solid_png_bytes(width: int = 80, height: int = 60, rgb: tuple[int, int, int] = (40, 140, 220)) -> bytes:
    """Create a valid RGB PNG image in memory using PyMuPDF."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("png")


def build_rich_sample_pdf(path: Path) -> Path:
    """Create a 4-page synthetic PDF exercising headings, tables, images, columns, rotation, and scans."""
    doc = pymupdf.open()

    # --- Page 1: Heading, colored box + text, hyphenated paragraph, list, code, table, embedded image ---
    p1 = doc.new_page(width=595, height=842)

    # Colored yellow banner behind heading text (tests clean_p001.png preserves shapes while stripping text)
    banner_rect = pymupdf.Rect(50, 40, 545, 90)
    p1.draw_rect(banner_rect, color=(0.8, 0.6, 0.0), fill=(1.0, 0.92, 0.55))
    p1.insert_text((65, 72), "Transformer Architecture Overview", fontsize=20, fontname="helv", color=(0, 0, 0))

    # Body paragraph with hyphenated line break
    p1.insert_text(
        (50, 120),
        "Modern neural networks use an efficient algo-\nrithm for parallel sequence modeling.",
        fontsize=11,
        fontname="helv",
    )

    # List item
    p1.insert_text((50, 165), "- Supports long-range attention dependencies cleanly", fontsize=11, fontname="helv")

    # Monospace code block
    p1.insert_text((50, 200), "def attention(q, k, v):\n    return softmax(q @ k.T) @ v", fontsize=10, fontname="cour")

    # Drawn 2x2 table with explicit border gridlines
    table_x = [50, 250, 450]
    table_y = [260, 290, 320]
    for y in table_y:
        p1.draw_line((table_x[0], y), (table_x[-1], y), color=(0, 0, 0), width=1.0)
    for x in table_x:
        p1.draw_line((x, table_y[0]), (x, table_y[-1]), color=(0, 0, 0), width=1.0)
    p1.insert_text((60, 280), "Model", fontsize=11, fontname="helv")
    p1.insert_text((260, 280), "Accuracy", fontsize=11, fontname="helv")
    p1.insert_text((60, 310), "Baseline", fontsize=11, fontname="helv")
    p1.insert_text((260, 310), "92.4%", fontsize=11, fontname="helv")

    # Embedded image
    img_bytes = make_solid_png_bytes(120, 80, (30, 160, 90))
    p1.insert_image(pymupdf.Rect(50, 360, 200, 460), stream=img_bytes)

    # --- Page 2: Two-column layout with full-width header ---
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((80, 60), "Full Width Section Header Spanning Across Both Columns", fontsize=16, fontname="helv")
    # Left column blocks (wrapped cleanly inside left half x=45..275)
    p2.insert_textbox(
        pymupdf.Rect(45, 100, 275, 180),
        "Left column first paragraph discussing background theory.",
        fontsize=11,
        fontname="helv",
    )
    p2.insert_textbox(
        pymupdf.Rect(45, 200, 275, 280),
        "Left column second paragraph continuing the explanation.",
        fontsize=11,
        fontname="helv",
    )
    # Right column blocks (wrapped cleanly inside right half x=320..550)
    p2.insert_textbox(
        pymupdf.Rect(320, 100, 550, 180),
        "Right column first paragraph showing experimental setup.",
        fontsize=11,
        fontname="helv",
    )
    p2.insert_textbox(
        pymupdf.Rect(320, 200, 550, 280),
        "Right column second paragraph summarizing final results.",
        fontsize=11,
        fontname="helv",
    )

    # --- Page 3: Rotated 90 degrees ---
    p3 = doc.new_page(width=595, height=842)
    p3.set_rotation(90)
    p3.insert_text((80, 100), "Rotated Landscape Page Content", fontsize=14, fontname="helv")

    # --- Page 4: Scanned image-only page (no extractable text) ---
    p4 = doc.new_page(width=595, height=842)
    scan_bytes = make_solid_png_bytes(200, 280, (235, 235, 235))
    p4.insert_image(pymupdf.Rect(20, 20, 575, 820), stream=scan_bytes)

    doc.save(path)
    doc.close()
    return path


def build_simple_pdf_bytes(text: str = "Hello world from pdf2html.") -> bytes:
    """Create minimal valid single-page PDF bytes."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), text, fontsize=12, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(
        "pdf2html.config.resolve_config_file", lambda explicit_path=None: None
    )
    return Settings(
        _env_file=None,
        pdf_dir=tmp_path / "pdfs",
        markdown_dir=tmp_path / "markdown",
        data_dir=tmp_path / "data",
        max_upload_mb=5,
        render_dpi=100,
    )


@pytest.fixture
def storage_service(test_settings: Settings) -> StorageService:
    return StorageService(test_settings)
