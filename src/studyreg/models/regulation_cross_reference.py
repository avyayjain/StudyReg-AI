"""ORM model for typed, institution-scoped legal cross-reference graph edges."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class RegulationCrossReference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Typed cross-reference edge with source provenance and resolution/review separation."""

    __tablename__ = "regulation_cross_references"
    __table_args__ = (
        UniqueConstraint(
            "source_regulation_version_id",
            "source_page_number",
            "normalized_identifier",
            "relationship_type",
            "referenced_text",
            name="uq_cross_ref_dedup",
        ),
        CheckConstraint("source_page_number >= 1", name="source_page_positive"),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="confidence_range",
        ),
        CheckConstraint(
            "relationship_type IN ('REFERENCES', 'AMENDS', 'SUPERSEDES', 'REPEALS', "
            "'TRANSITIONAL_RULE_FOR', 'IMPLEMENTS', 'SUPPLEMENTS')",
            name="relationship_type_valid",
        ),
        CheckConstraint(
            "resolution_status IN ('resolved', 'unresolved', 'ambiguous')",
            name="resolution_status_valid",
        ),
        CheckConstraint(
            "review_status IN ('detected', 'resolved', 'manually_reviewed', "
            "'confirmed_legal_relationship')",
            name="review_status_valid",
        ),
        Index("ix_cross_ref_institution_id", "institution_id"),
        Index("ix_cross_ref_source_version", "source_regulation_version_id"),
        Index("ix_cross_ref_target_version", "target_regulation_version_id"),
        Index("ix_cross_ref_resolution_status", "institution_id", "resolution_status"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.institutions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.source_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_regulation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulation_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_section_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.sections.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_paragraph_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.paragraphs.id", ondelete="SET NULL"),
        nullable=True,
    )

    referenced_text: Mapped[str] = mapped_column(String(500), nullable=False)
    normalized_ref_type: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_identifier: Mapped[str] = mapped_column(String(256), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String(64), nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    resolution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    review_status: Mapped[str] = mapped_column(String(64), nullable=False)

    target_regulation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulations.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_regulation_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulation_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_section_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.sections.id", ondelete="SET NULL"),
        nullable=True,
    )
    candidate_target_ids: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
