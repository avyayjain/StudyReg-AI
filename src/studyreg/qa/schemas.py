"""Domain-level schemas for evidence-grounded Q&A and safe abstention."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

QAStatus = Literal["answered", "abstained"]
AbstentionReason = Literal[
    "insufficient_evidence",
    "conflicting_evidence",
    "retrieval_failed",
    "generation_unavailable",
    "malformed_provider_output",
    "ungrounded_generation",
]


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One bounded, untrusted-data-wrapped evidence chunk with immutable provenance."""

    evidence_id: str
    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    institution_id: uuid.UUID
    study_program_id: uuid.UUID
    section_id: uuid.UUID | None
    content: str
    sanitized_context_text: str
    language: str
    page_start: int
    page_end: int
    rrf_score: float
    rerank_score: float | None
    rank: int


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    """Bounded context bundle constructed from HybridRetrievalResult."""

    items: tuple[EvidenceItem, ...]
    has_conflict: bool = False
    conflict_detail: str | None = None
    reranked: bool = False
    retrieval_fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class QACitation:
    """Verified citation reconstructed strictly from retrieved EvidenceItem provenance."""

    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    section_id: uuid.UUID | None
    page_start: int
    page_end: int
    language: str
    excerpt: str
    rrf_score: float
    rerank_score: float | None


@dataclass(frozen=True, slots=True)
class GeneratedAnswerDraft:
    """Raw structured output returned by an AnswerGenerationProvider."""

    status: QAStatus
    answer_text: str
    cited_chunk_ids: tuple[uuid.UUID, ...]
    abstention_reason: str | None = None
    provider_id: str = "unknown"
    model_id: str = "unknown"


@dataclass(frozen=True, slots=True)
class QAResult:
    """Final verified Q&A result with citations or safe abstention."""

    status: QAStatus
    abstained: bool
    answer: str
    citations: tuple[QACitation, ...]
    abstention_reason: AbstentionReason | None = None
    reranked: bool = False
    retrieval_fallback_reason: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    multi_regulation_used: bool = False
    regulations_consulted_count: int = 0
    cross_reference_hops: int = 0
    unresolved_references: tuple[str, ...] = ()
    inaccessible_references: tuple[str, ...] = ()
    conflicting_provisions: bool = False
    conflict_detail: str | None = None
