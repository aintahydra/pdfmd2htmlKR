"""Comprehensive unit tests for Phase 3: pluggable translators, 3-tier context, and orchestrator."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from pdf2html.config import Settings
from pdf2html.models.document import ContentBlock, PageData, TableCell
from pdf2html.models.translation import (
    CompleteEvent,
    ErrorEvent,
    PageTranslatedEvent,
    ProgressEvent,
    ProviderStatus,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)
from pdf2html.services.storage import StorageService
from pdf2html.services.translator import (
    AnthropicTranslator,
    BaseTranslator,
    DeepLTranslator,
    GeminiTranslator,
    GoogleFreeTranslator,
    OllamaTranslator,
    OpenAICompatTranslator,
    ProviderUnavailableError,
    RetriableTranslationError,
    TranslationOrchestrator,
    TranslatorRegistry,
    build_llm_prompts,
    build_page_order,
    chunk_translation_items,
    create_initial_context,
    extract_page_items,
    format_context_block,
    parse_llm_json_response,
    reconstruct_table_rows,
    retry_with_backoff,
    update_context,
)


# ---------------------------------------------------------------------------
# Helpers & Mock Translator
# ---------------------------------------------------------------------------


class RecordingContextTranslator(BaseTranslator):
    """Deterministic mock LLM translator recording received contexts and calls."""

    provider_id = "mock_llm"
    display_name = "Mock LLM"
    requires_api_key = False
    supports_context = True

    def __init__(
        self,
        *,
        omit_metadata: bool = False,
        fail_on_page_prefix: str | None = None,
        fatal_error: bool = False,
        delay_seconds: float = 0.0,
    ) -> None:
        self.omit_metadata = omit_metadata
        self.fail_on_page_prefix = fail_on_page_prefix
        self.fatal_error = fatal_error
        self.delay_seconds = delay_seconds
        self.calls: list[dict[str, Any]] = []

    async def probe(self) -> ProviderStatus:
        return ProviderStatus(
            provider_id=self.provider_id,
            display_name=self.display_name,
            requires_api_key=False,
            supports_context=True,
            available=True,
            status_message="Ready",
            models=["mock-1"],
            default_model="mock-1",
        )

    async def translate_batch(
        self,
        items: list[TranslationItem],
        model: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ko",
        context: TranslationContext | None = None,
    ) -> TranslationResult:
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)

        # Snapshot context as received before any updates
        self.calls.append(
            {
                "item_ids": [i.id for i in items],
                "model": model,
                "context": context.model_copy(deep=True) if context else None,
            }
        )

        if self.fatal_error:
            raise ProviderUnavailableError("Mock fatal auth failure")

        if self.fail_on_page_prefix and any(
            i.id.startswith(self.fail_on_page_prefix) for i in items
        ):
            raise RetriableTranslationError("Simulated transient failure")

        translations = {item.id: f"[KO] {item.text}" for item in items}
        if self.omit_metadata:
            return TranslationResult(translations=translations)

        return TranslationResult(
            translations=translations,
            new_glossary={f"term_{len(self.calls)}": f"용어_{len(self.calls)}"},
            summary_update=f"문서 요약 {len(self.calls)}단계 완료.",
        )


# ---------------------------------------------------------------------------
# 1. Step-by-step chunking, page ordering & retry backoff
# ---------------------------------------------------------------------------


def test_chunk_translation_items_respects_budget_and_preserves_order() -> None:
    items = [
        TranslationItem(id="b1", text="a" * 600),
        TranslationItem(id="b2", text="b" * 600),
        TranslationItem(id="b3", text="c" * 700),
        TranslationItem(id="b4", text="d" * 2500),  # single item > budget
        TranslationItem(id="b5", text="e" * 300),
    ]
    chunks = chunk_translation_items(items, max_chunk_chars=1500)
    assert [[i.id for i in c] for c in chunks] == [
        ["b1", "b2"],
        ["b3"],
        ["b4"],
        ["b5"],
    ]
    assert chunk_translation_items([], max_chunk_chars=1800) == []


def test_build_page_order_prioritizes_start_page() -> None:
    assert build_page_order(5, start_page=1) == [1, 2, 3, 4, 5]
    assert build_page_order(5, start_page=3) == [3, 4, 5, 1, 2]
    assert build_page_order(5, start_page=5) == [5, 1, 2, 3, 4]
    assert build_page_order(5, start_page=99) == [5, 1, 2, 3, 4]
    assert build_page_order(0, start_page=1) == []


async def test_retry_with_backoff_retries_transient_then_succeeds() -> None:
    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RetriableTranslationError("429 rate limit")
        return "ok"

    result = await retry_with_backoff(flaky, max_attempts=3, base_delay=0.001)
    assert result == "ok"
    assert attempts == 3


async def test_retry_with_backoff_does_not_retry_fatal_errors() -> None:
    attempts = 0

    async def fatal() -> str:
        nonlocal attempts
        attempts += 1
        raise ProviderUnavailableError("bad key")

    with pytest.raises(ProviderUnavailableError):
        await retry_with_backoff(fatal, max_attempts=3, base_delay=0.001)
    assert attempts == 1


# ---------------------------------------------------------------------------
# 2. Bounded 3-tier per-file TranslationContext & LLM JSON parsing
# ---------------------------------------------------------------------------


def test_context_3tier_accumulation_and_size_bounds() -> None:
    ctx = create_initial_context("aaaaaaaaaaaa", "ollama", "qwen2.5:7b")

    for step in range(1, 7):
        items = [
            TranslationItem(
                id=f"p1_b{step}",
                text=f"Chunk {step} introduces neural concept {step} " + ("detail " * 25),
            )
        ]
        result = TranslationResult(
            translations={
                f"p1_b{step}": f"청크 {step}는 신경망 개념 {step}을 소개한다 " + ("세부 " * 25)
            },
            new_glossary={f"concept_{step}": f"개념_{step}"},
            summary_update=("이 문서는 매우 긴 요약을 테스트한다. " * 25),
        )
        ctx = update_context(
            ctx,
            items,
            result,
            mode="full",
            max_glossary_terms=4,
            tail_blocks=3,
            max_summary_chars=350,
            max_tail_total_chars=500,
        )

    # Tier 1 summary capped at 350 chars
    assert len(ctx.summary) <= 350
    assert ctx.summary.endswith("...")

    # Tier 2 glossary capped at max_glossary_terms (keeps most recent 4)
    assert len(ctx.glossary) == 4
    assert list(ctx.glossary.keys()) == [
        "concept_3",
        "concept_4",
        "concept_5",
        "concept_6",
    ]

    # Tier 3 sliding tail bounded by tail_blocks and total char budget
    assert 1 <= len(ctx.recent_pairs) <= 3
    total_tail_chars = sum(len(p.source) + len(p.target) for p in ctx.recent_pairs)
    assert total_tail_chars <= 500


def test_context_modes_full_vs_sliding_vs_off() -> None:
    base_ctx = create_initial_context("bbbbbbbbbbbb", "ollama", "qwen2.5:7b")
    items = [TranslationItem(id="b1", text="KV cache reduces latency.")]
    res = TranslationResult(
        translations={"b1": "KV 캐시는 지연 시간을 줄인다."},
        new_glossary={"KV cache": "KV 캐시"},
        summary_update="이 문서는 KV 캐시 최적화를 다룬다.",
    )

    # full mode updates all 3 tiers and renders summary + glossary + recent pairs
    full_ctx = update_context(base_ctx, items, res, mode="full")
    assert full_ctx.summary == "이 문서는 KV 캐시 최적화를 다룬다."
    assert full_ctx.glossary == {"KV cache": "KV 캐시"}
    assert len(full_ctx.recent_pairs) == 1
    full_block = format_context_block(full_ctx, mode="full")
    assert "READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE)" in full_block
    assert "Document Summary So Far" in full_block
    assert "KV cache => KV 캐시" in full_block
    assert "Recent Translated Context" in full_block

    # sliding mode updates ONLY Tier 3 recent_pairs and hides summary/glossary in prompt
    sliding_ctx = update_context(base_ctx, items, res, mode="sliding")
    assert sliding_ctx.summary == ""
    assert sliding_ctx.glossary == {}
    assert len(sliding_ctx.recent_pairs) == 1
    sliding_block = format_context_block(full_ctx, mode="sliding")
    assert "READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE)" in sliding_block
    assert "Document Summary So Far" not in sliding_block
    assert "KV cache => KV 캐시" not in sliding_block
    assert "Recent Translated Context" in sliding_block

    # off mode makes no updates and emits empty context block
    off_ctx = update_context(base_ctx, items, res, mode="off")
    assert off_ctx.summary == ""
    assert off_ctx.glossary == {}
    assert off_ctx.recent_pairs == []
    assert format_context_block(full_ctx, mode="off") == ""


def test_parse_llm_json_response_graceful_fallbacks() -> None:
    items = [
        TranslationItem(id="p1_b001", text="Introduction"),
        TranslationItem(id="p1_b002", text="Methods"),
    ]

    # 1. Small model omits optional new_glossary & summary_update
    minimal = json.dumps({"translations": {"p1_b001": "서론", "p1_b002": "방법"}})
    res1 = parse_llm_json_response(minimal, items)
    assert res1.translations == {"p1_b001": "서론", "p1_b002": "방법"}
    assert res1.new_glossary == {}
    assert res1.summary_update is None

    # 2. Markdown code-fenced JSON with malformed glossary ignored gracefully
    fenced = (
        "Here is the JSON:\n```json\n"
        '{"translations": {"p1_b001": "서론", "p1_b002": "방법"}, "new_glossary": ["bad"]}\n'
        "```"
    )
    res2 = parse_llm_json_response(fenced, items)
    assert res2.translations == {"p1_b001": "서론", "p1_b002": "방법"}
    assert res2.new_glossary == {}

    # 3. Flat dict fallback when small model forgets top-level "translations" wrapper
    flat = json.dumps({"p1_b001": "서론", "p1_b002": "방법"})
    res3 = parse_llm_json_response(flat, items)
    assert res3.translations == {"p1_b001": "서론", "p1_b002": "방법"}

    # 4. Completely invalid output raises RetriableTranslationError
    with pytest.raises(RetriableTranslationError):
        parse_llm_json_response("not json at all", items)


def test_build_llm_prompts_delimits_readonly_context() -> None:
    ctx = create_initial_context("cccccccccccc", "ollama", "qwen2.5:7b")
    ctx.summary = "이 논문은 양자화를 다룬다."
    ctx.glossary = {"quantization": "양자화"}
    items = [TranslationItem(id="p2_b001", text="It improves throughput.")]

    sys_p, user_p = build_llm_prompts(items, context=ctx, context_mode="full")
    assert "NEVER translate or copy entries from the READ-ONLY REFERENCE CONTEXT" in sys_p
    assert "new_glossary" in sys_p
    assert "=== READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE) ===" in user_p
    assert "=== INPUT_ITEMS (TRANSLATE THESE) ===" in user_p
    assert "p2_b001" in user_p


# ---------------------------------------------------------------------------
# 3. Table cell extraction/reconstruction & skip heuristics
# ---------------------------------------------------------------------------


def test_extract_page_items_skips_korean_code_and_numbers_and_reconstructs_tables() -> None:
    table_block = ContentBlock(
        id="p1_b004",
        page_num=1,
        kind="table",
        table_has_header=True,
        table_rows=[
            ["Model", "Accuracy"],
            ["Baseline", "92.4%"],
        ],
        table_cells=[
            TableCell(id="p1_b004_r0_c0", row=0, col=0, text="Model"),
            TableCell(id="p1_b004_r0_c1", row=0, col=1, text="Accuracy"),
            TableCell(id="p1_b004_r1_c0", row=1, col=0, text="Baseline"),
            TableCell(id="p1_b004_r1_c1", row=1, col=1, text="92.4%"),
        ],
    )
    page = PageData(
        page_num=1,
        blocks=[
            ContentBlock(id="p1_b001", page_num=1, kind="heading", text="Introduction"),
            ContentBlock(
                id="p1_b002",
                page_num=1,
                kind="paragraph",
                text="이 문단은 이미 한국어로 작성되어 있습니다.",
            ),
            ContentBlock(
                id="p1_b003",
                page_num=1,
                kind="code",
                text="def foo(): return 42",
                skip_translation=True,
            ),
            table_block,
            ContentBlock(
                id="p1_b005",
                page_num=1,
                kind="image",
                text="Figure 1",
                image_path="img_p001_00.png",
                skip_translation=True,
            ),
        ],
    )

    items, passthrough = extract_page_items(page, skip_korean=True)
    item_ids = [i.id for i in items]

    # Only English heading and non-numeric table cells should be sent for translation
    assert item_ids == ["p1_b001", "p1_b004_r0_c0", "p1_b004_r0_c1", "p1_b004_r1_c0"]
    # Korean paragraph, code block, numeric cell, and image are preserved verbatim
    assert passthrough["p1_b002"] == "이 문단은 이미 한국어로 작성되어 있습니다."
    assert passthrough["p1_b003"] == "def foo(): return 42"
    assert passthrough["p1_b004_r1_c1"] == "92.4%"
    assert passthrough["p1_b005"] == "Figure 1"

    # Reconstruct 2D table rows after translating cells
    translated_map = {
        "p1_b004_r0_c0": "모델",
        "p1_b004_r0_c1": "정확도",
        "p1_b004_r1_c0": "베이스라인",
        "p1_b004_r1_c1": "92.4%",
    }
    rows = reconstruct_table_rows(table_block, translated_map)
    assert rows == [
        ["모델", "정확도"],
        ["베이스라인", "92.4%"],
    ]


# ---------------------------------------------------------------------------
# 4. Concrete Backends (mocked HTTP / SDK)
# ---------------------------------------------------------------------------


async def test_google_free_translator_batch_and_fallback(test_settings: Settings) -> None:
    translator = GoogleFreeTranslator(test_settings, retry_base_delay=0.001)
    status = await translator.probe()
    assert status.available is True
    assert status.requires_api_key is False
    assert status.supports_context is False

    items = [
        TranslationItem(id="b1", text="Hello world"),
        TranslationItem(id="b2", text="Deep learning"),
    ]

    # Batch path succeeds via sentinel split
    with patch.object(
        GoogleFreeTranslator,
        "_translate_sync",
        return_value="안녕하세요\n[[[PDF2HTML_SEP_9F8E7D]]]\n딥러닝",
    ):
        res = await translator.translate_batch(items)
        assert res.translations == {"b1": "안녕하세요", "b2": "딥러닝"}

    # Fallback per-item path when sentinel gets altered/dropped
    calls: list[str] = []

    def fake_sync(self: GoogleFreeTranslator, text: str, src: str, tgt: str) -> str:
        calls.append(text)
        if "[[[PDF2HTML_SEP_9F8E7D]]]" in text:
            return "broken merged output without sentinel"
        return f"KO:{text}"

    with patch.object(GoogleFreeTranslator, "_translate_sync", new=fake_sync):
        res_fb = await translator.translate_batch(items)
        assert res_fb.translations == {"b1": "KO:Hello world", "b2": "KO:Deep learning"}
        assert len(calls) == 3  # 1 failed batch + 2 individual fallbacks


async def test_gemini_translator_missing_key_and_mocked_call(test_settings: Settings) -> None:
    # Missing API key -> unavailable gracefully
    t_no_key = GeminiTranslator(test_settings, retry_base_delay=0.001)
    status = await t_no_key.probe()
    assert status.available is False
    assert "GEMINI_API_KEY" in status.status_message
    with pytest.raises(ProviderUnavailableError):
        await t_no_key.translate_batch([TranslationItem(id="b1", text="Hello")])

    # Mocked google-genai client
    captured: dict[str, Any] = {}

    async def fake_generate_content(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return SimpleNamespace(
            text=json.dumps(
                {
                    "translations": {"b1": "안녕"},
                    "new_glossary": {"Transformer": "트랜스포머"},
                    "summary_update": "트랜스포머 개요.",
                }
            )
        )

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=fake_generate_content)
        )
    )
    cfg = test_settings.model_copy(update={"gemini_api_key": "test-gemini-key"})
    t_ok = GeminiTranslator(cfg, client=fake_client, retry_base_delay=0.001)
    assert (await t_ok.probe()).available is True

    ctx = create_initial_context("111111111111", "gemini", "gemini-2.5-flash")
    res = await t_ok.translate_batch(
        [TranslationItem(id="b1", text="Hello")], context=ctx
    )
    assert res.translations == {"b1": "안녕"}
    assert res.new_glossary == {"Transformer": "트랜스포머"}
    assert res.summary_update == "트랜스포머 개요."
    assert captured["model"] == "gemini-2.5-flash"


async def test_openai_translator_missing_key_and_mocked_call(test_settings: Settings) -> None:
    t_no_key = OpenAICompatTranslator(test_settings, retry_base_delay=0.001)
    status = await t_no_key.probe()
    assert status.available is False
    assert "OPENAI_API_KEY" in status.status_message

    async def fake_create(**kwargs: Any) -> Any:
        assert kwargs["response_format"] == {"type": "json_object"}
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({"translations": {"b1": "테스트 문장"}})
                    )
                )
            ]
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )
    cfg = test_settings.model_copy(
        update={
            "openai_api_key": "sk-test",
            "openai_base_url": "http://localhost:8080/v1",
        }
    )
    t_ok = OpenAICompatTranslator(cfg, client=fake_client, retry_base_delay=0.001)
    probe_ok = await t_ok.probe()
    assert probe_ok.available is True
    assert "localhost:8080" in probe_ok.status_message

    res = await t_ok.translate_batch([TranslationItem(id="b1", text="Test sentence")])
    assert res.translations == {"b1": "테스트 문장"}


async def test_anthropic_translator_missing_key_and_mocked_call(
    test_settings: Settings,
) -> None:
    t_no_key = AnthropicTranslator(test_settings, retry_base_delay=0.001)
    status = await t_no_key.probe()
    assert status.available is False
    assert "ANTHROPIC_API_KEY" in status.status_message
    with pytest.raises(ProviderUnavailableError):
        await t_no_key.translate_batch([TranslationItem(id="b1", text="Hello")])

    captured: dict[str, Any] = {}
    attempts = 0

    async def fake_create(**kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            err = RuntimeError("overloaded")
            err.status_code = 529
            raise err
        captured.update(kwargs)
        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="text",
                    text=json.dumps(
                        {
                            "translations": {"b1": "클로드 번역"},
                            "new_glossary": {"Constitutional AI": "헌법적 AI"},
                            "summary_update": "안전한 정렬 기법을 다룬다.",
                        }
                    ),
                )
            ]
        )

    fake_client = SimpleNamespace(messages=SimpleNamespace(create=fake_create))
    cfg = test_settings.model_copy(
        update={
            "anthropic_api_key": "sk-ant-test",
            "anthropic_model": "claude-sonnet-4-5",
        }
    )
    t_ok = AnthropicTranslator(cfg, client=fake_client, retry_base_delay=0.001)
    probe_ok = await t_ok.probe()
    assert probe_ok.available is True
    assert probe_ok.supports_context is True
    assert probe_ok.default_model == "claude-sonnet-4-5"

    ctx = create_initial_context("222222222222", "anthropic", "claude-sonnet-4-5")
    res = await t_ok.translate_batch(
        [TranslationItem(id="b1", text="Claude translation")], context=ctx
    )
    assert attempts == 2  # Retried once on HTTP 529 overloaded
    assert res.translations == {"b1": "클로드 번역"}
    assert res.new_glossary == {"Constitutional AI": "헌법적 AI"}
    assert res.summary_update == "안전한 정렬 기법을 다룬다."
    assert captured["model"] == "claude-sonnet-4-5"
    assert "system" in captured


async def test_deepl_translator_missing_key_and_mocked_batch(test_settings: Settings) -> None:
    t_no_key = DeepLTranslator(test_settings, retry_base_delay=0.001)
    assert (await t_no_key.probe()).available is False
    assert t_no_key.supports_context is False

    seen: dict[str, Any] = {}

    class FakeDeepLClient:
        def translate_text(self, texts: list[str], **kwargs: Any) -> list[Any]:
            seen["texts"] = texts
            seen["kwargs"] = kwargs
            return [SimpleNamespace(text=f"KO({t})") for t in texts]

    cfg = test_settings.model_copy(update={"deepl_api_key": "deepl-key"})
    t_ok = DeepLTranslator(cfg, client=FakeDeepLClient(), retry_base_delay=0.001)
    assert (await t_ok.probe()).available is True

    items = [
        TranslationItem(id="b1", text="First"),
        TranslationItem(id="b2", text="Second"),
    ]
    res = await t_ok.translate_batch(items, source_lang="auto", target_lang="ko")
    assert res.translations == {"b1": "KO(First)", "b2": "KO(Second)"}
    assert seen["kwargs"] == {"target_lang": "KO"}


async def test_ollama_translator_probe_chat_fallback_and_offline(
    test_settings: Settings,
) -> None:
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "llama3.2:3b"}, {"name": "qwen2.5:7b"}]},
            )
        if request.url.path == "/api/chat":
            payload = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(payload)
            # Simulate a small model returning ONLY `translations` (omitting glossary/summary)
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"translations": {"p1_b001": "안녕하세요"}}),
                    }
                },
            )
        return httpx.Response(404)

    cfg = test_settings.model_copy(
        update={
            "ollama_base_url": "http://127.0.0.1:11434",
            "ollama_model": "qwen2.5:7b",
            "ollama_num_ctx": 8192,
        }
    )
    ollama = OllamaTranslator(
        cfg, transport=httpx.MockTransport(handler), retry_base_delay=0.001
    )

    status = await ollama.probe()
    assert status.available is True
    assert status.models == ["llama3.2:3b", "qwen2.5:7b"]
    assert status.default_model == "qwen2.5:7b"

    ctx = create_initial_context("dddddddddddd", "ollama", "qwen2.5:7b")
    res = await ollama.translate_batch(
        [TranslationItem(id="p1_b001", text="Hello")], context=ctx
    )
    assert res.translations == {"p1_b001": "안녕하세요"}
    assert res.new_glossary == {}
    assert res.summary_update is None
    assert captured_payloads[0]["options"]["num_ctx"] == 8192
    assert captured_payloads[0]["format"] == "json"

    # Offline Ollama must degrade gracefully in probe() and raise ProviderUnavailableError in translate
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    offline = OllamaTranslator(
        cfg, transport=httpx.MockTransport(offline_handler), retry_base_delay=0.001
    )
    off_status = await offline.probe()
    assert off_status.available is False
    assert "offline" in off_status.status_message.lower()
    with pytest.raises(ProviderUnavailableError):
        await offline.translate_batch([TranslationItem(id="p1_b001", text="Hello")])


# ---------------------------------------------------------------------------
# 5. Registry & Orchestrator (rolling context, resume, isolation, locking)
# ---------------------------------------------------------------------------


async def test_registry_concurrent_probe_all(test_settings: Settings) -> None:
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    registry = TranslatorRegistry(test_settings)
    registry.register(
        OllamaTranslator(
            test_settings, transport=httpx.MockTransport(offline_handler)
        )
    )

    statuses = await registry.probe_all()
    by_id = {s.provider_id: s for s in statuses}
    assert set(by_id.keys()) == {"google", "ollama", "gemini", "openai", "anthropic", "deepl"}
    assert by_id["google"].available is True
    assert by_id["ollama"].available is False
    assert by_id["gemini"].available is False
    assert by_id["openai"].available is False
    assert by_id["anthropic"].available is False
    assert by_id["deepl"].available is False


async def test_orchestrator_rolling_context_resume_and_file_isolation(
    test_settings: Settings,
    storage_service: StorageService,
) -> None:
    # Create two distinct Markdown documents with multiple sections
    md_a = (
        "# Section One\n\n"
        + ("Neural architecture overview paragraph. " * 20)
        + "\n\n# Section Two\n\n"
        + ("Experimental evaluation and metrics paragraph. " * 20)
        + "\n\n# Section Three\n\n"
        + ("Final conclusion and future work paragraph. " * 20)
    )
    md_b = "# Separate Document\n\nThis document belongs to a completely different topic."

    cfg = test_settings.model_copy(
        update={
            "max_chunk_chars": 400,
            "context_mode": "full",
            "context_tail_blocks": 3,
            "max_glossary_terms": 10,
        }
    )
    storage = StorageService(cfg)
    meta_a = await storage.save_upload("doc_a.md", md_a.encode("utf-8"))
    meta_b = await storage.save_upload("doc_b.md", md_b.encode("utf-8"))
    assert meta_a.page_count >= 3

    mock_llm = RecordingContextTranslator()
    registry = TranslatorRegistry(cfg)
    registry.register(mock_llm)
    orchestrator = TranslationOrchestrator(storage, registry, cfg)

    # First run: disconnect right after page 1 completes (tests incremental cache + resume)
    pages_done = 0

    async def disconnect_after_one() -> bool:
        return pages_done >= 1

    first_events = []
    async for ev in orchestrator.stream_document_translation(
        meta_a.doc_id,
        provider="mock_llm",
        model="mock-1",
        is_disconnected=disconnect_after_one,
    ):
        first_events.append(ev)
        if isinstance(ev, PageTranslatedEvent):
            pages_done += 1

    assert sum(isinstance(e, PageTranslatedEvent) for e in first_events) == 1
    assert not any(isinstance(e, CompleteEvent) for e in first_events)

    # Persisted cache & context after interruption
    partial_cache = storage.load_translation_cache(meta_a.doc_id, "mock_llm", "mock-1")
    assert partial_cache is not None
    assert partial_cache.completed_pages == [1]
    partial_ctx = storage.load_translation_context(meta_a.doc_id, "mock_llm", "mock-1")
    assert partial_ctx is not None
    assert partial_ctx.summary != ""
    assert len(partial_ctx.glossary) >= 1
    assert len(partial_ctx.recent_pairs) >= 1

    # Second run: resume doc A — page 1 comes from cache, remaining pages receive persisted context
    calls_before_resume = len(mock_llm.calls)
    resume_events = [
        ev
        async for ev in orchestrator.stream_document_translation(
            meta_a.doc_id, provider="mock_llm", model="mock-1"
        )
    ]
    page_events = [e for e in resume_events if isinstance(e, PageTranslatedEvent)]
    assert len(page_events) == meta_a.page_count
    assert page_events[0].page_num == 1
    assert page_events[0].from_cache is True
    assert all(pe.from_cache is False for pe in page_events[1:])
    assert isinstance(resume_events[-1], CompleteEvent)
    assert resume_events[-1].completed_count == meta_a.page_count

    # Verify resumed calls actually received the persisted rolling context from page 1
    first_resumed_call = mock_llm.calls[calls_before_resume]
    assert first_resumed_call["context"] is not None
    assert first_resumed_call["context"].summary == partial_ctx.summary
    assert len(first_resumed_call["context"].glossary) >= 1
    assert len(first_resumed_call["context"].recent_pairs) >= 1

    # Translate doc B and confirm its initial context is completely isolated from doc A
    calls_before_b = len(mock_llm.calls)
    _ = [
        ev
        async for ev in orchestrator.stream_document_translation(
            meta_b.doc_id, provider="mock_llm", model="mock-1"
        )
    ]
    first_b_call = mock_llm.calls[calls_before_b]
    assert first_b_call["context"] is not None
    assert first_b_call["context"].doc_id == meta_b.doc_id
    assert first_b_call["context"].summary == ""
    assert first_b_call["context"].glossary == {}
    assert first_b_call["context"].recent_pairs == []


async def test_orchestrator_small_model_omits_metadata_still_keeps_sliding_tail(
    test_settings: Settings,
) -> None:
    md = (
        "# Part 1\n\n"
        + ("First section discussing quantization. " * 20)
        + "\n\n# Part 2\n\n"
        + ("Second section evaluating it on benchmarks. " * 20)
    )
    cfg = test_settings.model_copy(update={"max_chunk_chars": 400, "context_mode": "full"})
    storage = StorageService(cfg)
    meta = await storage.save_upload("small_model.md", md.encode("utf-8"))

    small_llm = RecordingContextTranslator(omit_metadata=True)
    registry = TranslatorRegistry(cfg)
    registry.register(small_llm)
    orchestrator = TranslationOrchestrator(storage, registry, cfg)

    events = [
        ev
        async for ev in orchestrator.stream_document_translation(
            meta.doc_id, provider="mock_llm", model="small-3b"
        )
    ]
    assert isinstance(events[-1], CompleteEvent)
    ctx = storage.load_translation_context(meta.doc_id, "mock_llm", "small-3b")
    assert ctx is not None
    assert ctx.summary == ""
    assert ctx.glossary == {}
    # Deterministic Tier 3 sliding tail still populated despite omitted LLM metadata
    assert len(ctx.recent_pairs) >= 1


async def test_orchestrator_start_page_order_and_concurrent_lock(
    test_settings: Settings,
) -> None:
    md = (
        "# Page 1\n\n"
        + ("Alpha content here. " * 25)
        + "\n\n# Page 2\n\n"
        + ("Beta content here. " * 25)
        + "\n\n# Page 3\n\n"
        + ("Gamma content here. " * 25)
    )
    cfg = test_settings.model_copy(update={"max_chunk_chars": 600})
    storage = StorageService(cfg)
    meta = await storage.save_upload("ordered.md", md.encode("utf-8"))
    assert meta.page_count == 3

    mock_llm = RecordingContextTranslator(delay_seconds=0.02)
    registry = TranslatorRegistry(cfg)
    registry.register(mock_llm)
    orchestrator = TranslationOrchestrator(storage, registry, cfg)

    async def collect(start_page: int) -> list[PageTranslatedEvent]:
        out: list[PageTranslatedEvent] = []
        async for ev in orchestrator.stream_document_translation(
            meta.doc_id, provider="mock_llm", model="mock-1", start_page=start_page
        ):
            if isinstance(ev, PageTranslatedEvent):
                out.append(ev)
        return out

    # Launch two concurrent streams starting at page 2
    res1, res2 = await asyncio.gather(collect(2), collect(2))
    assert [e.page_num for e in res1] == [2, 3, 1]
    assert [e.page_num for e in res2] == [2, 3, 1]

    # Because of per-(doc_id, provider, model) locking, each page is translated only ONCE
    total_fresh = sum(not e.from_cache for e in res1) + sum(not e.from_cache for e in res2)
    assert total_fresh == 3


async def test_orchestrator_fatal_and_nonfatal_error_events(
    test_settings: Settings,
) -> None:
    md = (
        "# Page 1\n\n"
        + ("First page text. " * 25)
        + "\n\n# Page 2\n\n"
        + ("Second page text. " * 25)
    )
    cfg = test_settings.model_copy(update={"max_chunk_chars": 350})
    storage = StorageService(cfg)
    meta = await storage.save_upload("errors.md", md.encode("utf-8"))
    assert meta.page_count >= 2

    # Non-fatal error on page 1 allows page 2 to succeed
    partial_fail_llm = RecordingContextTranslator(fail_on_page_prefix="p1_")
    registry = TranslatorRegistry(cfg)
    registry.register(partial_fail_llm)
    orchestrator = TranslationOrchestrator(storage, registry, cfg)

    events = [
        ev
        async for ev in orchestrator.stream_document_translation(
            meta.doc_id, provider="mock_llm", model="m1"
        )
    ]
    errors = [e for e in events if isinstance(e, ErrorEvent)]
    translated = [e for e in events if isinstance(e, PageTranslatedEvent)]
    assert len(errors) == 1
    assert errors[0].page_num == 1
    assert errors[0].fatal is False
    assert any(t.page_num == 2 for t in translated)
    assert isinstance(events[-1], CompleteEvent)

    # Fatal error stops stream immediately
    fatal_llm = RecordingContextTranslator(fatal_error=True)
    registry.register(fatal_llm)
    fatal_events = [
        ev
        async for ev in orchestrator.stream_document_translation(
            meta.doc_id, provider="mock_llm", model="m2"
        )
    ]
    assert any(isinstance(e, ErrorEvent) and e.fatal for e in fatal_events)
    assert not any(isinstance(e, CompleteEvent) for e in fatal_events)
