"""Provider-independent schemas for hybrid retrieval."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class RetrievalScope:
    """All authorization, applicability and source eligibility filters for one retrieval."""

    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    permitted_visibilities: tuple[str, ...]
    regulation_version_id: uuid.UUID | None = None
    effective_on: date | None = None
    effective_corpus_fingerprint: str | None = None

    def cache_scope_key(self) -> str:
        version = str(self.regulation_version_id) if self.regulation_version_id else "current"
        effective_on = (
            self.effective_on.isoformat() if self.effective_on is not None else "unbounded"
        )
        fingerprint = self.effective_corpus_fingerprint or "unknown"
        return "|".join(
            (
                str(self.study_program_id),
                str(self.institution_id),
                version,
                effective_on,
                ",".join(sorted(self.permitted_visibilities)),
                fingerprint,
            )
        )


@dataclass(frozen=True, slots=True)
class RetrievalCandidate:
    """One immutable candidate chunk returned by BM25 or vector retrieval."""

    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    institution_id: uuid.UUID
    study_program_id: uuid.UUID
    section_id: uuid.UUID | None
    content: str
    language: str
    page_start: int
    page_end: int
    score: float
    rank: int
    provider: str
    model_name: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
            raise ValueError("candidate score must be numeric.")
        if not math.isfinite(float(self.score)):
            raise ValueError("candidate score must be finite.")
        if self.rank < 1:
            raise ValueError("candidate rank must be at least 1.")
        if self.page_start < 1 or self.page_end < self.page_start:
            raise ValueError("candidate page range is invalid.")


@dataclass(frozen=True, slots=True)
class HybridCandidate:
    """RRF-fused candidate with immutable source provenance."""

    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    institution_id: uuid.UUID
    study_program_id: uuid.UUID
    section_id: uuid.UUID | None
    content: str
    language: str
    page_start: int
    page_end: int
    rrf_score: float


@dataclass(frozen=True, slots=True)
class RerankedCandidate:
    """Reranked (or RRF-fallback) candidate with immutable provenance."""

    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    institution_id: uuid.UUID
    study_program_id: uuid.UUID
    section_id: uuid.UUID | None
    content: str
    language: str
    page_start: int
    page_end: int
    rrf_score: float
    rerank_score: float | None
    rank: int
    provider: str
    model_name: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.rrf_score, bool) or not isinstance(self.rrf_score, (int, float)):
            raise ValueError("rrf_score must be numeric.")
        if not math.isfinite(float(self.rrf_score)):
            raise ValueError("rrf_score must be finite.")
        if self.rerank_score is not None:
            if isinstance(self.rerank_score, bool) or not isinstance(
                self.rerank_score, (int, float)
            ):
                raise ValueError("rerank_score must be numeric.")
            if not math.isfinite(float(self.rerank_score)):
                raise ValueError("rerank_score must be finite.")
        if isinstance(self.rank, bool) or self.rank < 1:
            raise ValueError("candidate rank must be at least 1.")
        if self.page_start < 1 or self.page_end < self.page_start:
            raise ValueError("candidate page range is invalid.")


@dataclass(frozen=True, slots=True)
class HybridRetrievalResult:
    """Final hybrid retrieval output with explicit rerank/fallback telemetry."""

    candidates: tuple[RerankedCandidate, ...]
    reranked: bool
    fallback_reason: str | None = None
    reranker_provider: str | None = None
    reranker_model: str | None = None
    bm25_candidate_count: int = 0
    vector_candidate_count: int = 0
    rrf_candidate_count: int = 0
