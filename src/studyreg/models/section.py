"""ORM model for hierarchical document sections within a source PDF."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from studyreg.models.source_document import SourceDocument


class Section(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a structural heading/section node inside a single SourceDocument.

    Note: Nesting reflects document layout hierarchy only; legal cross-references
    are never inferred from heading nesting.
    """

    __tablename__ = "sections"
    __table_args__ = (
        UniqueConstraint("id", "source_document_id", name="uq_sections_id_source_doc"),
        ForeignKeyConstraint(
            ["parent_section_id", "source_document_id"],
            ["studyreg.sections.id", "studyreg.sections.source_document_id"],
            ondelete="RESTRICT",
            name="fk_sections_parent_same_doc",
        ),
        CheckConstraint(
            "parent_section_id IS NULL OR parent_section_id <> id",
            name="not_self_parent",
        ),
        CheckConstraint("display_order >= 0", name="display_order_non_negative"),
        Index("ix_sections_source_document_id", "source_document_id"),
        Index("ix_sections_parent_section_id", "parent_section_id"),
        Index("ix_sections_source_doc_display_order", "source_document_id", "display_order"),
        Index("ix_sections_section_number", "section_number"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.source_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    parent_section_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    section_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    heading: Mapped[str] = mapped_column(String(500), nullable=False)
    section_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)

    source_document: Mapped[SourceDocument] = relationship("SourceDocument")
    parent: Mapped[Section | None] = relationship(
        "Section",
        remote_side="Section.id",
        foreign_keys="[Section.parent_section_id]",
        back_populates="children",
        overlaps="source_document",
    )
    children: Mapped[list[Section]] = relationship(
        "Section",
        foreign_keys="[Section.parent_section_id]",
        back_populates="parent",
        passive_deletes=True,
        overlaps="source_document",
    )

    @validates("heading", "section_path")
    def _validate_required_text(self, key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string.")
        return value.strip()

    @validates("display_order")
    def _validate_display_order(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("display_order must be a non-negative integer.")
        return value

    @validates("parent_section_id")
    def _validate_parent_section_id(self, _key: str, value: uuid.UUID | None) -> uuid.UUID | None:
        if value is not None and self.id is not None and value == self.id:
            raise ValueError("A section cannot be its own parent.")
        return value

    @validates("parent")
    def _validate_parent_obj(self, _key: str, value: Section | None) -> Section | None:
        if value is not None:
            if value is self or (self.id is not None and value.id == self.id):
                raise ValueError("A section cannot be its own parent.")
            if (
                self.source_document_id is not None
                and value.source_document_id is not None
                and value.source_document_id != self.source_document_id
            ):
                raise ValueError(
                    "Parent and child sections must belong to the same source document."
                )
            if self.source_document_id is None and value.source_document_id is not None:
                self.source_document_id = value.source_document_id
        return value

    def __repr__(self) -> str:
        return (
            f"Section(id={self.id!r}, source_document_id={self.source_document_id!r}, "
            f"section_number={self.section_number!r}, heading={self.heading!r})"
        )
