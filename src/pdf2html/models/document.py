"""Document structure models shared across PDF and Markdown pipelines."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class BBox(BaseModel):
    """Bounding box in PDF points and normalized page percentages [0..100]."""

    x0: float
    y0: float
    x1: float
    y1: float
    x_pct: float = Field(ge=0.0, le=100.0)
    y_pct: float = Field(ge=0.0, le=100.0)
    w_pct: float = Field(ge=0.0, le=100.0)
    h_pct: float = Field(ge=0.0, le=100.0)

    @classmethod
    def from_coords(
        cls,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        page_width: float,
        page_height: float,
    ) -> BBox:
        """Construct a BBox from page-space coordinates and page dimensions."""
        pw = max(page_width, 1e-6)
        ph = max(page_height, 1e-6)
        cx0 = max(0.0, min(x0, pw))
        cy0 = max(0.0, min(y0, ph))
        cx1 = max(cx0, min(x1, pw))
        cy1 = max(cy0, min(y1, ph))
        return cls(
            x0=round(cx0, 2),
            y0=round(cy0, 2),
            x1=round(cx1, 2),
            y1=round(cy1, 2),
            x_pct=round((cx0 / pw) * 100.0, 4),
            y_pct=round((cy0 / ph) * 100.0, 4),
            w_pct=round(((cx1 - cx0) / pw) * 100.0, 4),
            h_pct=round(((cy1 - cy0) / ph) * 100.0, 4),
        )


class TextStyle(BaseModel):
    """Dominant block-level typography style extracted from PDF spans."""

    font_size: float = 11.0
    is_bold: bool = False
    is_italic: bool = False
    is_monospace: bool = False
    color_hex: str = "#111111"
    align: Literal["left", "center", "right", "justify"] = "left"


class TableCell(BaseModel):
    """Single table cell with deterministic translation ID and optional bbox."""

    id: str  # e.g., "p1_b004_r0_c2"
    row: int
    col: int
    text: str = ""
    bbox: BBox | None = None


class ContentBlock(BaseModel):
    """Unified semantic content unit for both PDF and Markdown documents."""

    id: str  # e.g., "p1_b003"
    page_num: int = Field(ge=1)
    kind: Literal[
        "heading",
        "paragraph",
        "list_item",
        "blockquote",
        "code",
        "table",
        "image",
    ]
    bbox: BBox | None = None
    text: str = ""
    heading_level: int | None = Field(default=None, ge=1, le=6)
    code_lang: str | None = None
    list_depth: int = Field(default=0, ge=0)
    style: TextStyle | None = None
    table_rows: list[list[str]] | None = None
    table_has_header: bool = False
    table_cells: list[TableCell] | None = None
    image_path: str | None = None
    skip_translation: bool = False


class PageData(BaseModel):
    """One physical PDF page or one logical Markdown section."""

    page_num: int = Field(ge=1)
    width: float = 0.0
    height: float = 0.0
    title: str | None = None
    is_scanned: bool = False
    blocks: list[ContentBlock] = Field(default_factory=list)


class DocumentMetadata(BaseModel):
    """Document summary stored in metadata.json and returned by list/upload APIs."""

    doc_id: str
    doc_type: Literal["pdf", "markdown"] = "pdf"
    filename: str
    file_size: int = Field(ge=0)
    page_count: int = Field(ge=0)
    has_scanned_pages: bool = False
    created_at: str
    available_translations: list[str] = Field(default_factory=list)


class ExtractedDocument(BaseModel):
    """Full extracted structure persisted in data/<doc_id>/extracted.json."""

    metadata: DocumentMetadata
    pages: list[PageData] = Field(default_factory=list)
