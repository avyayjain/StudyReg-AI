"""Deterministic query optimization and compact evidence formatting (no LLM calls)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from studyreg.qa.schemas import EvidenceItem

_WHITESPACE_RE = re.compile(r"\s+")
_LEADING_FILLER_RE = re.compile(
    r"(?i)^(?:"
    r"(?:hi|hello|hey|hallo|moin|servus)[,!.\s]+|"
    r"(?:quick\s+question|kurze\s+frage)[,:\s—-]+|"
    r"(?:i\s+wanted\s+to\s+know|can\s+you\s+tell\s+me|could\s+you\s+tell\s+me|"
    r"ich\s+wollte\s+(?:mal\s+)?wissen|ich\s+wollte\s+fragen|kannst\s+du\s+mir\s+sagen|"
    r"k[öo]nnen\s+sie\s+mir\s+sagen)[,:\s]*(?:whether|if|ob)?\s*"
    r")+"
)


def optimize_query(original_query: str) -> str:
    """Return a compact query without mutating legal terms, numbers, dates, or negation.

    Falls back to whitespace-collapsed original if stripping filler leaves fewer than 3 words.
    """
    collapsed = _WHITESPACE_RE.sub(" ", original_query).strip()
    if not collapsed:
        return ""
    stripped = _LEADING_FILLER_RE.sub("", collapsed).strip()
    if len(stripped.split()) >= 3:
        return stripped
    return collapsed


def deduplicate_evidence(evidence: Sequence[EvidenceItem]) -> list[EvidenceItem]:
    """Drop duplicate chunk_ids or identical normalized text while keeping top-ranked order."""
    seen_ids: set[object] = set()
    seen_texts: set[str] = set()
    unique: list[EvidenceItem] = []
    for item in evidence:
        norm_text = _WHITESPACE_RE.sub(" ", item.sanitized_context_text).strip().lower()
        if item.chunk_id in seen_ids or norm_text in seen_texts:
            continue
        seen_ids.add(item.chunk_id)
        seen_texts.add(norm_text)
        unique.append(item)
    return unique


def format_compact_context_blocks(evidence: Sequence[EvidenceItem]) -> list[str]:
    """Format evidence with only chunk_id and page range (other UUIDs come from retrieval)."""
    return [
        f'<ev id="{item.chunk_id}" p="{item.page_start}-{item.page_end}">\n'
        f"{item.sanitized_context_text}\n"
        "</ev>"
        for item in evidence
    ]
