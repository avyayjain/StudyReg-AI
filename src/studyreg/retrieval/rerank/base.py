"""Reranker protocol and strict provenance-preserving output validation."""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence

from studyreg.retrieval.base import CrossEncoderRerankerProvider
from studyreg.retrieval.schemas import HybridCandidate, RerankedCandidate


def validate_and_reconstruct_reranked(
    candidates: Sequence[HybridCandidate],
    reranked_outputs: object,
    *,
    top_k: int,
    default_provider: str,
    default_model: str | None = None,
) -> tuple[RerankedCandidate, ...]:
    """Validate reranker output structure/IDs/scores and reconstruct from original objects."""
    if isinstance(top_k, bool) or top_k < 1:
        raise ValueError("top_k must be a positive integer.")
    if not isinstance(reranked_outputs, Sequence) or isinstance(reranked_outputs, (str, bytes)):
        raise ValueError("Reranker output must be a sequence of RerankedCandidate objects.")

    by_id: dict[uuid.UUID, HybridCandidate] = {c.chunk_id: c for c in candidates}
    max_expected = min(top_k, len(by_id))
    if len(reranked_outputs) > max_expected:
        raise ValueError("Reranker returned more candidates than allowed.")

    seen: set[uuid.UUID] = set()
    scored_pairs: list[tuple[HybridCandidate, float, str, str | None]] = []
    for item in reranked_outputs:
        if not isinstance(item, RerankedCandidate):
            raise ValueError("Reranker output item must be a RerankedCandidate.")
        if item.chunk_id not in by_id:
            raise ValueError("Reranker returned an unknown chunk_id.")
        if item.chunk_id in seen:
            raise ValueError("Reranker returned duplicate chunk_id values.")
        if item.rerank_score is None or isinstance(item.rerank_score, bool):
            raise ValueError("Reranker score must be a finite float.")
        score = float(item.rerank_score)
        if not math.isfinite(score):
            raise ValueError("Reranker score must be finite.")
        seen.add(item.chunk_id)
        original = by_id[item.chunk_id]
        provider = item.provider.strip() if item.provider.strip() else default_provider
        model_name = item.model_name if item.model_name is not None else default_model
        scored_pairs.append((original, score, provider, model_name))

    scored_pairs.sort(key=lambda pair: (-pair[1], str(pair[0].chunk_id)))

    reconstructed: list[RerankedCandidate] = []
    for rank, (original, score, provider, model_name) in enumerate(scored_pairs, start=1):
        reconstructed.append(
            RerankedCandidate(
                chunk_id=original.chunk_id,
                source_document_id=original.source_document_id,
                regulation_id=original.regulation_id,
                regulation_version_id=original.regulation_version_id,
                institution_id=original.institution_id,
                study_program_id=original.study_program_id,
                section_id=original.section_id,
                content=original.content,
                language=original.language,
                page_start=original.page_start,
                page_end=original.page_end,
                rrf_score=original.rrf_score,
                rerank_score=score,
                rank=rank,
                provider=provider,
                model_name=model_name,
            )
        )
    return tuple(reconstructed)


__all__ = ["CrossEncoderRerankerProvider", "validate_and_reconstruct_reranked"]
