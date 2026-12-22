"""Deterministic Reciprocal Rank Fusion."""

from __future__ import annotations

from collections.abc import Iterable

from studyreg.retrieval.schemas import HybridCandidate, RetrievalCandidate


def reciprocal_rank_fusion(
    candidates_by_provider: Iterable[tuple[str, tuple[RetrievalCandidate, ...]]],
    *,
    rrf_k: int = 60,
) -> tuple[HybridCandidate, ...]:
    if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k != 60:
        raise ValueError("rrf_k must equal 60 per ADR 0006.")

    fused: dict[str, tuple[RetrievalCandidate, float]] = {}
    for _provider, candidates in candidates_by_provider:
        for rank, candidate in enumerate(candidates, start=1):
            key = str(candidate.chunk_id)
            previous = fused.get(key)
            if previous is None:
                fused[key] = (candidate, 1.0 / (rrf_k + rank))
            else:
                fused[key] = (previous[0], previous[1] + 1.0 / (rrf_k + rank))

    ordered = sorted(
        fused.items(),
        key=lambda item: (-item[1][1], str(item[0])),
    )
    return tuple(
        HybridCandidate(
            chunk_id=candidate.chunk_id,
            source_document_id=candidate.source_document_id,
            regulation_id=candidate.regulation_id,
            regulation_version_id=candidate.regulation_version_id,
            institution_id=candidate.institution_id,
            study_program_id=candidate.study_program_id,
            section_id=candidate.section_id,
            content=candidate.content,
            language=candidate.language,
            page_start=candidate.page_start,
            page_end=candidate.page_end,
            rrf_score=score,
        )
        for _, (candidate, score) in ordered
    )
