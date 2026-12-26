"""FastAPI integration tests for Phase 4: providers, documents, SSE translation, export, and security."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from pdf2html.config import Settings
from pdf2html.main import create_app
from pdf2html.models.translation import (
    ProviderStatus,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)
from pdf2html.services.translator import BaseTranslator, OllamaTranslator
from tests.conftest import build_rich_sample_pdf, build_simple_pdf_bytes


class MockApiTranslator(BaseTranslator):
    """Fast deterministic mock translator for API integration tests."""

    provider_id = "mock_api"
    display_name = "Mock API Translator"
    requires_api_key = False
    supports_context = True

    def __init__(self) -> None:
        self.call_count = 0

    async def probe(self) -> ProviderStatus:
        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=False,
            supports_context=True,
            available=True,
            status_message="Ready (mock)",
            models=["mock-v1"],
            default_model="mock-v1",
        )

    async def translate_batch(
        self,
        items: list[TranslationItem],
        model: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ko",
        context: TranslationContext | None = None,
    ) -> TranslationResult:
        self.call_count += 1
        return TranslationResult(
            translations={item.id: f"[번역] {item.text}" for item in items},
            new_glossary={"Transformer": "트랜스포머"},
            summary_update="트랜스포머 구조와 성능을 설명하는 문서이다.",
        )


def parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse raw `text/event-stream` response body into `(event_name, json_data)` pairs."""
    events: list[tuple[str, dict[str, Any]]] = []
    event_name = "message"
    data_lines: list[str] = []

    for line in raw_text.splitlines():
        if not line.strip():
            if data_lines:
                events.append((event_name, json.loads("\n".join(data_lines))))
                event_name = "message"
                data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())

    if data_lines:
        events.append((event_name, json.loads("\n".join(data_lines))))

    return events


@pytest.fixture
def api_app(test_settings: Settings, tmp_path: Path):
    cfg = test_settings.model_copy(
        update={
            "web_dir": tmp_path / "web",
            "max_upload_mb": 1,
        }
    )
    app = create_app(cfg)

    # Replace Ollama with an instant offline mock so tests never hit external/local sockets
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline in test", request=request)

    app.state.translator_registry.register(
        OllamaTranslator(cfg, transport=httpx.MockTransport(offline_handler))
    )
    mock_translator = MockApiTranslator()
    app.state.translator_registry.register(mock_translator)
    return app, mock_translator


def test_list_providers_endpoint(api_app) -> None:
    app, _ = api_app
    with TestClient(app) as client:
        resp = client.get("/api/providers")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["default_provider"] == "ollama"
        by_id = {p["provider_id"]: p for p in payload["providers"]}
        assert {"google", "ollama", "gemini", "openai", "anthropic", "deepl", "mock_api"} <= set(
            by_id.keys()
        )
        assert by_id["google"]["available"] is True
        assert by_id["mock_api"]["available"] is True
        assert by_id["ollama"]["available"] is False


def test_full_pdf_lifecycle_sse_cache_export_and_delete(
    api_app, tmp_path: Path
) -> None:
    app, mock_translator = api_app
    sample_pdf = build_rich_sample_pdf(tmp_path / "rich_sample.pdf")
    pdf_bytes = sample_pdf.read_bytes()

    with TestClient(app) as client:
        # 1. Upload PDF
        up = client.post(
            "/api/documents",
            files={"file": ("rich_sample.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 201
        meta = up.json()
        doc_id = meta["doc_id"]
        assert meta["doc_type"] == "pdf"
        assert meta["filename"] == "rich_sample.pdf"
        assert meta["page_count"] == 4
        assert (app.state.settings.pdf_dir_path / "rich_sample.pdf").is_file()

        # 2. List documents
        listing = client.get("/api/documents")
        assert listing.status_code == 200
        docs = listing.json()
        assert any(d["doc_id"] == doc_id for d in docs)

        # 3. Get extracted structure
        detail = client.get(f"/api/documents/{doc_id}")
        assert detail.status_code == 200
        extracted = detail.json()
        assert len(extracted["pages"]) == 4

        # 4. Raw PDF & source endpoints
        raw_pdf = client.get(f"/api/documents/{doc_id}/pdf")
        assert raw_pdf.status_code == 200
        assert raw_pdf.headers["content-type"].startswith("application/pdf")
        assert raw_pdf.content.startswith(b"%PDF-")

        raw_src = client.get(f"/api/documents/{doc_id}/source")
        assert raw_src.status_code == 200
        assert raw_src.content == raw_pdf.content

        # 5. Page image fetch (orig & clean) + bounds check
        orig_img = client.get(f"/api/documents/{doc_id}/pages/1/image?kind=orig")
        assert orig_img.status_code == 200
        assert orig_img.headers["content-type"] == "image/png"
        assert orig_img.content.startswith(b"\x89PNG\r\n\x1a\n")

        clean_img = client.get(f"/api/documents/{doc_id}/pages/1/image?kind=clean")
        assert clean_img.status_code == 200
        assert clean_img.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert clean_img.content != orig_img.content

        oob = client.get(f"/api/documents/{doc_id}/pages/99/image?kind=orig")
        assert oob.status_code == 400

        # 6. Extracted embedded image asset fetch
        img_blocks = [
            b
            for p in extracted["pages"]
            for b in p["blocks"]
            if b["kind"] == "image" and b["image_path"]
        ]
        assert len(img_blocks) >= 1
        asset_name = img_blocks[0]["image_path"]
        asset_resp = client.get(f"/api/documents/{doc_id}/assets/{asset_name}")
        assert asset_resp.status_code == 200
        assert asset_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

        # 7. SSE translation stream starting at page 2 -> prioritizes [2, 3, 4, 1]
        sse1 = client.get(
            f"/api/documents/{doc_id}/translate/stream",
            params={"provider": "mock_api", "model": "mock-v1", "start_page": 2},
        )
        assert sse1.status_code == 200
        assert sse1.headers["content-type"].startswith("text/event-stream")
        events1 = parse_sse_events(sse1.text)

        page_events1 = [data for name, data in events1 if name == "page_translated"]
        assert [e["page_num"] for e in page_events1] == [2, 3, 4, 1]
        assert all(e["from_cache"] is False for e in page_events1)
        assert events1[-1][0] == "complete"
        assert events1[-1][1] == {"completed_count": 4, "total_pages": 4}
        calls_after_first = mock_translator.call_count
        assert calls_after_first > 0

        # 8. Cache reuse on second SSE stream (zero additional translator calls)
        sse2 = client.get(
            f"/api/documents/{doc_id}/translate/stream",
            params={"provider": "mock_api", "model": "mock-v1", "start_page": 1},
        )
        assert sse2.status_code == 200
        events2 = parse_sse_events(sse2.text)
        page_events2 = [data for name, data in events2 if name == "page_translated"]
        assert [e["page_num"] for e in page_events2] == [1, 2, 3, 4]
        assert all(e["from_cache"] is True for e in page_events2)
        assert mock_translator.call_count == calls_after_first

        # 9. Fetch cached translations + per-file context
        cached_resp = client.get(
            f"/api/documents/{doc_id}/translations",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert cached_resp.status_code == 200
        cached = cached_resp.json()
        assert cached["cached"] is True
        assert cached["completed_pages"] == [1, 2, 3, 4]
        assert any("[번역]" in v for v in cached["translations"].values())
        assert cached["context"] is not None
        assert cached["context"]["glossary"]["Transformer"] == "트랜스포머"

        # 10. Standalone HTML export embeds Base64 images and translated Korean text
        export = client.get(
            f"/api/documents/{doc_id}/export/html",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert export.status_code == 200
        assert export.headers["content-type"].startswith("text/html")
        assert "attachment;" in export.headers["content-disposition"]
        html_body = export.text
        assert "<!DOCTYPE html>" in html_body
        assert "<style>" in html_body
        assert "[번역]" in html_body
        assert "data:image/png;base64," in html_body

        # 11. Delete translation cache (clears both cache & context)
        del_tr = client.delete(
            f"/api/documents/{doc_id}/translations",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert del_tr.status_code == 200
        assert del_tr.json()["deleted"] is True

        after_clear = client.get(
            f"/api/documents/{doc_id}/translations",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert after_clear.status_code == 200
        assert after_clear.json()["cached"] is False
        assert after_clear.json()["context"] is None

        # 12. Delete document cleanly
        del_doc = client.delete(f"/api/documents/{doc_id}")
        assert del_doc.status_code == 200
        assert del_doc.json() == {"deleted": True, "doc_id": doc_id}
        assert not (app.state.settings.pdf_dir_path / "rich_sample.pdf").exists()
        assert client.get(f"/api/documents/{doc_id}").status_code == 404


def test_markdown_upload_and_xss_escaping_in_html_export(api_app) -> None:
    app, _ = api_app
    malicious_md = (
        "# Heading <script>alert('xss')</script>\n\n"
        'Paragraph with <img src=x onerror="alert(1)"> injection.\n\n'
        "| Col A | Col B |\n| --- | --- |\n| <b>bold</b> | <script>evil()</script> |\n\n"
        "```html\n<script>console.log('code')</script>\n```\n"
    )

    with TestClient(app) as client:
        up = client.post(
            "/api/documents",
            files={"file": ("xss_test.md", malicious_md.encode("utf-8"), "text/markdown")},
        )
        assert up.status_code == 201
        doc_id = up.json()["doc_id"]
        assert up.json()["doc_type"] == "markdown"

        # PDF-only endpoints reject Markdown docs cleanly
        assert client.get(f"/api/documents/{doc_id}/pdf").status_code == 400
        assert (
            client.get(f"/api/documents/{doc_id}/pages/1/image?kind=orig").status_code
            == 400
        )

        # Raw Markdown source works
        src = client.get(f"/api/documents/{doc_id}/source")
        assert src.status_code == 200
        assert "Heading <script>" in src.text

        # Translate & export HTML
        sse = client.get(
            f"/api/documents/{doc_id}/translate/stream",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert sse.status_code == 200

        export = client.get(
            f"/api/documents/{doc_id}/export/html",
            params={"provider": "mock_api", "model": "mock-v1"},
        )
        assert export.status_code == 200
        body = export.text

        # Zero unescaped script tags or inline event handlers
        assert "<script>" not in body
        assert 'onerror="alert(1)"' not in body
        assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in body
        assert "&lt;script&gt;evil()&lt;/script&gt;" in body


def test_security_path_traversal_and_validation_errors(api_app) -> None:
    app, _ = api_app
    pdf_bytes = build_simple_pdf_bytes("Simple test page.")

    with TestClient(app) as client:
        # Upload valid PDF
        doc_id = client.post(
            "/api/documents",
            files={"file": ("valid.pdf", pdf_bytes, "application/pdf")},
        ).json()["doc_id"]

        # Invalid doc_id rejected with 400
        assert client.get("/api/documents/not-a-valid-id").status_code == 400
        assert client.get("/api/documents/ZZZZZZZZZZZZ").status_code == 400

        # Non-existent valid-hex doc_id returns 404
        assert client.get("/api/documents/deadbeef0000").status_code == 404
        assert (
            client.get("/api/documents/deadbeef0000/translate/stream").status_code
            == 404
        )

        # Asset path traversal rejected with 400
        assert (
            client.get(f"/api/documents/{doc_id}/assets/..%2Fmetadata.json").status_code
            == 400
        )
        assert (
            client.get(f"/api/documents/{doc_id}/assets/sub/file.png").status_code
            == 400
        )
        assert (
            client.get(f"/api/documents/{doc_id}/assets/missing.png").status_code == 404
        )

        # Invalid file extension & fake PDF rejected with 400
        bad_ext = client.post(
            "/api/documents",
            files={"file": ("virus.exe", b"MZ...", "application/octet-stream")},
        )
        assert bad_ext.status_code == 400

        fake_pdf = client.post(
            "/api/documents",
            files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
        )
        assert fake_pdf.status_code == 400

        # Oversized upload rejected with 413 (max_upload_mb=1 in api_app fixture)
        oversized = b"%PDF-1.4\n" + (b"0" * (1024 * 1024 + 128))
        too_big = client.post(
            "/api/documents",
            files={"file": ("huge.pdf", oversized, "application/pdf")},
        )
        assert too_big.status_code == 413


def test_static_web_ui_serving_does_not_shadow_api(
    test_settings: Settings, tmp_path: Path
) -> None:
    web_dir = tmp_path / "web"
    (web_dir / "css").mkdir(parents=True)
    (web_dir / "index.html").write_text("<html><body>pdf2html UI</body></html>", encoding="utf-8")
    (web_dir / "css" / "styles.css").write_text("body { color: #111; }", encoding="utf-8")

    cfg = test_settings.model_copy(update={"web_dir": web_dir})
    app = create_app(cfg)

    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "pdf2html UI" in root.text

        css = client.get("/css/styles.css")
        assert css.status_code == 200
        assert "color: #111" in css.text

        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"


def test_real_web_ui_assets_served_and_safe(test_settings: Settings) -> None:
    """Verify the built web/ frontend assets serve cleanly and avoid raw innerHTML."""
    app = create_app(test_settings)

    with TestClient(app) as client:
        for path, expected_snippet in [
            ("/", "pdf2html"),
            ("/css/styles.css", "--font-kr"),
            ("/js/app.js", "EventSource"),
            ("/js/library.js", "/api/documents"),
            ("/js/viewer_sidebyside.js", "renderBlocksIntoContainer"),
            ("/js/viewer_overlay.js", "createOverlayViewer"),
        ]:
            resp = client.get(path)
            assert resp.status_code == 200, f"Failed to serve {path}: {resp.status_code}"
            assert expected_snippet in resp.text
            if path.startswith("/js/"):
                assert "innerHTML" not in resp.text

