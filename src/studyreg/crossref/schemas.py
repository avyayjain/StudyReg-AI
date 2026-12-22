"""Domain schemas for legal cross-reference extraction, resolution, and typed graph edges."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

CrossReferenceRelationshipType = Literal[
    "REFERENCES",
    "AMENDS",
    "SUPERSEDES",
    "REPEALS",
    "TRANSITIONAL_RULE_FOR",
    "IMPLEMENTS",
    "SUPPLEMENTS",
]

CrossReferenceResolutionStatus = Literal["resolved", "unresolved", "ambiguous"]
CrossReferenceReviewStatus = Literal[
    "detected",
    "resolved",
    "manually_reviewed",
    "confirmed_legal_relationship",
]


@dataclass(frozen=True, slots=True)
class ExtractedCrossReference:
    """One extracted legal cross-reference with source provenance and resolution state."""

    source_document_id: uuid.UUID
    source_regulation_id: uuid.UUID
    source_regulation_version_id: uuid.UUID
    source_page_number: int
    source_section_id: uuid.UUID | None
    source_paragraph_id: uuid.UUID | None
    referenced_text: str
    normalized_ref_type: str
    normalized_identifier: str
    relationship_type: CrossReferenceRelationshipType
    extraction_method: str
    confidence: float
    resolution_status: CrossReferenceResolutionStatus = "unresolved"
    review_status: CrossReferenceReviewStatus = "detected"
    target_regulation_id: uuid.UUID | None = None
    target_regulation_version_id: uuid.UUID | None = None
    target_section_id: uuid.UUID | None = None
    candidate_target_ids: tuple[uuid.UUID, ...] = ()
    target_hint: str | None = None
