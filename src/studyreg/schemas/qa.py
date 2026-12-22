"""Pydantic request and response schemas for the protected cited Q&A endpoint."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QARequest(BaseModel):
    """Request payload for program-scoped cited question answering."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=3, max_length=2000)
    regulation_version_id: uuid.UUID | None = None
    effective_on: date | None = None

    @field_validator("question")
    @classmethod
    def _validate_non_blank_question(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("question must contain at least 3 non-whitespace characters.")
        return stripped


class QACitationResponse(BaseModel):
    """Immutable provenance citation returned with a grounded Q&A answer."""

    model_config = ConfigDict(frozen=True)

    chunk_id: uuid.UUID
    source_document_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    section_id: uuid.UUID | None = None
    page_start: int = Field(ge=1)
    page_end: int = Field(ge=1)
    language: str
    excerpt: str
    rrf_score: float
    rerank_score: float | None = None


class QAResponse(BaseModel):
    """Structured Q&A response with verified citations or explicit safe abstention."""

    model_config = ConfigDict(frozen=True)

    status: Literal["answered", "abstained"]
    abstained: bool
    abstention_reason: str | None = None
    answer: str
    citations: list[QACitationResponse] = Field(default_factory=list)
    reranked: bool = False
    retrieval_fallback_reason: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    multi_regulation_used: bool = False
    regulations_consulted_count: int = 0
    cross_reference_hops: int = 0
    unresolved_references: list[str] = Field(default_factory=list)
    inaccessible_references: list[str] = Field(default_factory=list)
    conflicting_provisions: bool = False
    conflict_detail: str | None = None
