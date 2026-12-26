"""Bounded 3-tier per-file translation context manager."""

from __future__ import annotations

from typing import Literal

from pdf2html.models.translation import (
    ContextPair,
    TranslationContext,
    TranslationItem,
    TranslationResult,
)

ContextMode = Literal["full", "sliding", "off"]

DEFAULT_MAX_SUMMARY_CHARS = 350
DEFAULT_MAX_TAIL_TOTAL_CHARS = 500
DEFAULT_MAX_PAIR_FIELD_CHARS = 160


def _truncate_text(text: str, max_chars: int) -> str:
    """Normalize whitespace and truncate text cleanly to `max_chars`."""
    cleaned = " ".join(text.split()).strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return cleaned[: max_chars - 3].rstrip() + "..."


def create_initial_context(
    doc_id: str,
    provider: str,
    model: str,
    tone: str = "자연스러운 한국어 기술 문어체(~한다/~이다)",
) -> TranslationContext:
    """Create a fresh per-file TranslationContext."""
    return TranslationContext(
        doc_id=doc_id,
        provider=provider,
        model=model,
        tone=tone,
        summary="",
        glossary={},
        recent_pairs=[],
    )


def update_context(
    ctx: TranslationContext,
    items: list[TranslationItem],
    result: TranslationResult,
    *,
    mode: ContextMode = "full",
    max_glossary_terms: int = 40,
    tail_blocks: int = 3,
    max_summary_chars: int = DEFAULT_MAX_SUMMARY_CHARS,
    max_tail_total_chars: int = DEFAULT_MAX_TAIL_TOTAL_CHARS,
) -> TranslationContext:
    """Return an updated, strictly bounded TranslationContext after a batch finishes.

    - mode == "off": returns a copy unchanged.
    - mode == "sliding": updates only Tier 3 (recent source->target pairs).
    - mode == "full": updates Tier 1 (summary), Tier 2 (glossary), and Tier 3 (recent pairs).
    """
    updated = ctx.model_copy(deep=True)
    if mode == "off":
        return updated

    if mode == "full":
        # Tier 1: Rolling summary (gracefully preserved if LLM omitted summary_update)
        if isinstance(result.summary_update, str) and result.summary_update.strip():
            updated.summary = _truncate_text(result.summary_update, max_summary_chars)
        elif updated.summary:
            updated.summary = _truncate_text(updated.summary, max_summary_chars)

        # Tier 2: Per-file glossary (merge new terms, enforce cap)
        if max_glossary_terms <= 0:
            updated.glossary = {}
        else:
            merged: dict[str, str] = dict(updated.glossary)
            if result.new_glossary:
                for raw_src, raw_tgt in result.new_glossary.items():
                    src = " ".join(str(raw_src).split()).strip()
                    tgt = " ".join(str(raw_tgt).split()).strip()
                    if not src or not tgt:
                        continue
                    # Move refreshed key to end so most recent entries are retained
                    if src in merged:
                        del merged[src]
                    merged[src] = _truncate_text(tgt, 80)

            # Enforce max_glossary_terms cap by retaining the most recent entries
            if len(merged) > max_glossary_terms:
                trimmed_items = list(merged.items())[-max_glossary_terms:]
                merged = dict(trimmed_items)
            updated.glossary = merged

    # Tier 3: Deterministic sliding tail window (both "full" and "sliding" modes)
    if tail_blocks <= 0 or max_tail_total_chars <= 0:
        updated.recent_pairs = []
        return updated

    pairs = list(updated.recent_pairs)
    for item in items:
        translated = result.translations.get(item.id)
        if not translated:
            continue
        src = _truncate_text(item.text, DEFAULT_MAX_PAIR_FIELD_CHARS)
        tgt = _truncate_text(translated, DEFAULT_MAX_PAIR_FIELD_CHARS)
        if src and tgt:
            pairs.append(ContextPair(source=src, target=tgt))

    # Keep only the last `tail_blocks` pairs
    pairs = pairs[-tail_blocks:]

    # Enforce total char budget (~500 chars) while keeping at least the newest pair (trimmed)
    def _pair_len(p: ContextPair) -> int:
        return len(p.source) + len(p.target)

    while len(pairs) > 1 and sum(_pair_len(p) for p in pairs) > max_tail_total_chars:
        pairs.pop(0)

    if len(pairs) == 1 and _pair_len(pairs[0]) > max_tail_total_chars:
        half = max(16, max_tail_total_chars // 2)
        pairs[0] = ContextPair(
            source=_truncate_text(pairs[0].source, half),
            target=_truncate_text(pairs[0].target, half),
        )

    updated.recent_pairs = pairs
    return updated


def format_context_block(
    ctx: TranslationContext | None,
    *,
    mode: ContextMode = "full",
) -> str:
    """Format a bounded read-only reference context block for LLM prompts."""
    if ctx is None or mode == "off":
        return ""

    lines: list[str] = []
    if ctx.tone:
        lines.append(f"- Preferred Korean Tone: {ctx.tone}")

    if mode == "full":
        if ctx.summary:
            lines.append(f"- Document Summary So Far: {ctx.summary}")
        if ctx.glossary:
            lines.append("- Established Terminology Glossary (keep consistent):")
            for src, tgt in ctx.glossary.items():
                lines.append(f"  * {src} => {tgt}")

    if ctx.recent_pairs:
        lines.append("- Recent Translated Context (for pronoun/flow continuity only):")
        for pair in ctx.recent_pairs:
            lines.append(f"  * SRC: {pair.source}")
            lines.append(f"    KO : {pair.target}")

    if not lines:
        return ""

    body = "\n".join(lines)
    return (
        "=== READ-ONLY REFERENCE CONTEXT (DO NOT TRANSLATE) ===\n"
        f"{body}\n"
        "=== END READ-ONLY REFERENCE CONTEXT ==="
    )
