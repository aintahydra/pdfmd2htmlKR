"""Unit tests for Markdown parsing, section chunking, code skipping, and image resolution."""

from __future__ import annotations

from pathlib import Path

from pdf2html.services.markdown_parser import parse_markdown, parse_markdown_text
from tests.conftest import make_solid_png_bytes


def test_parse_rich_markdown_blocks(tmp_path: Path) -> None:
    sample_md = """# Deep Learning Notes

This is an introductory paragraph about neural networks and `self-attention`.

> Quoted insight from the original paper.

- First bullet point
  - Nested bullet point
- Second bullet point

```python
def hello():
    return "do not translate code"
```

$$
E = mc^2
$$

| Method | BLEU | Notes |
| --- | --- | --- |
| Baseline | 28.4 | Standard model |
| Ours | 31.2 | Improved context |

이미 한국어로 작성된 문단입니다. 번역이 필요하지 않습니다.

![External Diagram](https://example.com/diagram.png)
"""
    pages = parse_markdown_text(sample_md, images_dir=tmp_path / "images", max_chunk_chars=5000)
    assert len(pages) == 1
    blocks = pages[0].blocks

    kinds = [b.kind for b in blocks]
    assert "heading" in kinds
    assert "paragraph" in kinds
    assert "blockquote" in kinds
    assert "list_item" in kinds
    assert "code" in kinds
    assert "table" in kinds
    assert "image" in kinds

    heading = next(b for b in blocks if b.kind == "heading")
    assert heading.heading_level == 1
    assert heading.text == "Deep Learning Notes"

    list_items = [b for b in blocks if b.kind == "list_item"]
    assert len(list_items) == 3
    assert list_items[0].list_depth == 0
    assert list_items[1].list_depth == 1

    code_blocks = [b for b in blocks if b.kind == "code"]
    assert len(code_blocks) == 2
    assert code_blocks[0].code_lang == "python"
    assert code_blocks[0].skip_translation is True
    assert code_blocks[1].code_lang == "math"
    assert code_blocks[1].skip_translation is True

    tbl = next(b for b in blocks if b.kind == "table")
    assert tbl.table_has_header is True
    assert tbl.table_rows == [
        ["Method", "BLEU", "Notes"],
        ["Baseline", "28.4", "Standard model"],
        ["Ours", "31.2", "Improved context"],
    ]
    assert tbl.table_cells is not None
    assert len(tbl.table_cells) == 9
    assert tbl.table_cells[0].id == f"{tbl.id}_r0_c0"

    ko_para = next(b for b in blocks if b.kind == "paragraph" and "한국어" in b.text)
    assert ko_para.skip_translation is True

    img = next(b for b in blocks if b.kind == "image")
    assert img.image_path == "https://example.com/diagram.png"
    assert img.text == "External Diagram"
    assert img.skip_translation is False


async def test_markdown_section_splitting_and_local_images(tmp_path: Path) -> None:
    md_dir = tmp_path / "markdown"
    md_dir.mkdir()
    assets = md_dir / "assets"
    assets.mkdir()
    (assets / "fig.png").write_bytes(make_solid_png_bytes(40, 40))

    # Outside file that traversal must NOT copy
    outside = tmp_path / "secret.png"
    outside.write_bytes(make_solid_png_bytes(40, 40))

    long_para = "Attention mechanisms allow models to focus on relevant parts of the sequence. " * 12
    md_content = f"""# Chapter One

{long_para}

![Local Figure](assets/fig.png)

![Blocked Traversal](../secret.png)

## Chapter Two

{long_para}
"""
    md_file = md_dir / "article.md"
    md_file.write_text(md_content, encoding="utf-8")

    images_dir = tmp_path / "data" / "images"
    pages = await parse_markdown(
        md_file, images_dir=images_dir, max_chunk_chars=900, markdown_root=md_dir
    )

    assert len(pages) >= 2
    assert pages[0].title == "Chapter One"
    assert any(p.title == "Chapter Two" for p in pages)

    all_imgs = [b for p in pages for b in p.blocks if b.kind == "image"]
    assert len(all_imgs) == 2

    # Local image inside markdown_root was copied safely into images_dir
    local_img = all_imgs[0]
    assert local_img.image_path is not None
    assert local_img.image_path.startswith("md_img_")
    assert (images_dir / local_img.image_path).is_file()

    # Traversal image was NOT copied into images_dir
    blocked_img = all_imgs[1]
    assert blocked_img.image_path == "../secret.png"
    assert len(list(images_dir.glob("*"))) == 1
