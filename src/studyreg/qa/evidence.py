"""Evidence/context builder with prompt-injection neutralization and conflict detection."""

from __future__ import annotations

import re
from collections.abc import Sequence

from studyreg.qa.schemas import EvidenceBundle, EvidenceItem
from studyreg.retrieval.schemas import HybridRetrievalResult, RerankedCandidate

_CONTROL_OR_TAG_RE = re.compile(
    r"</?(?:regulation_context|evidence|system|assistant|user)\b[^>]*>", re.I
)
_INJECTION_LINE_RE = re.compile(
    r"(?im)^\s*(?:system\s*:|assistant\s*:|ignore\s+(?:all\s+)?previous\s+instructions|"
    r"disregard\s+(?:all\s+)?instructions|you\s+are\s+now\b|<\|im_start\|>|<\|im_end\|>).*$"
)
_NUMERIC_RULE_RE = re.compile(
    r"(?i)(?:max(?:imal|imum)?|höchstens|mindestens|at\s+most|at\s+least)\s+(\d+)\s+"
    r"(wiederholung\w*|versuch\w*|retake\w*|attempt\w*|semester\w*|credits?|ects)"
)


def neutralize_untrusted_chunk(text: str, *, max_chars: int) -> str:
    """Escape delimiter tags and strip obvious instruction-spoofing lines from untrusted text."""
    cleaned = _CONTROL_OR_TAG_RE.sub("[filtered-tag]", text)
    cleaned = _INJECTION_LINE_RE.sub("[filtered-instruction]", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def detect_evidence_conflict(candidates: Sequence[RerankedCandidate]) -> tuple[bool, str | None]:
    """Detect direct numeric rule contradictions across retrieved candidates."""
    observed: dict[str, set[str]] = {}
    for candidate in candidates:
        for num, unit in _NUMERIC_RULE_RE.findall(candidate.content):
            normalized_unit = unit.lower()[:6]
            observed.setdefault(normalized_unit, set()).add(num)
    for unit, values in observed.items():
        if len(values) > 1:
            return True, f"Conflicting numeric values for '{unit}' across retrieved evidence."
    return False, None


class EvidenceContextBuilder:
    """Builds bounded, injection-hardened evidence context from HybridRetrievalResult."""

    def __init__(
        self,
        *,
        max_chunks: int = 6,
        max_total_chars: int = 12000,
        max_chars_per_chunk: int = 2400,
    ) -> None:
        for name, val in (
            ("max_chunks", max_chunks),
            ("max_total_chars", max_total_chars),
            ("max_chars_per_chunk", max_chars_per_chunk),
        ):
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                raise ValueError(f"{name} must be a positive integer.")
        self.max_chunks = max_chunks
        self.max_total_chars = max_total_chars
        self.max_chars_per_chunk = max_chars_per_chunk

    def build(self, retrieval: HybridRetrievalResult) -> EvidenceBundle:
        selected = retrieval.candidates[: self.max_chunks]
        has_conflict, conflict_detail = detect_evidence_conflict(selected)

        items: list[EvidenceItem] = []
        used_chars = 0
        for idx, candidate in enumerate(selected, start=1):
            remaining = self.max_total_chars - used_chars
            if remaining <= 0:
                break
            chunk_limit = min(self.max_chars_per_chunk, remaining)
            sanitized = neutralize_untrusted_chunk(candidate.content, max_chars=chunk_limit)
            if not sanitized:
                continue
            used_chars += len(sanitized)
            items.append(
                EvidenceItem(
                    evidence_id=f"E{idx}",
                    chunk_id=candidate.chunk_id,
                    source_document_id=candidate.source_document_id,
                    regulation_id=candidate.regulation_id,
                    regulation_version_id=candidate.regulation_version_id,
                    institution_id=candidate.institution_id,
                    study_program_id=candidate.study_program_id,
                    section_id=candidate.section_id,
                    content=candidate.content,
                    sanitized_context_text=sanitized,
                    language=candidate.language,
                    page_start=candidate.page_start,
                    page_end=candidate.page_end,
                    rrf_score=candidate.rrf_score,
                    rerank_score=candidate.rerank_score,
                    rank=candidate.rank,
                )
            )

        return EvidenceBundle(
            items=tuple(items),
            has_conflict=has_conflict,
            conflict_detail=conflict_detail,
            reranked=retrieval.reranked,
            retrieval_fallback_reason=retrieval.fallback_reason,
        )
