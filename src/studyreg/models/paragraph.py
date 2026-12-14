"""ORM model for extracted verbatim paragraphs anchored to pages and optional sections."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from studyreg.models.document_page import DocumentPage
    from studyreg.models.section import Section


class Paragraph(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents an extracted paragraph preserving original PDF text verbatim."""

    __tablename__ = "paragraphs"
    __table_args__ = (
        UniqueConstraint("id", "source_document_id", name="uq_paragraphs_id_source_doc"),
        ForeignKeyConstraint(
            ["document_page_id", "source_document_id"],
            ["studyreg.document_pages.id", "studyreg.document_pages.source_document_id"],
            ondelete="RESTRICT",
            name="fk_paragraphs_page_same_doc",
        ),
        ForeignKeyConstraint(
            ["section_id", "source_document_id"],
            ["studyreg.sections.id", "studyreg.sections.source_document_id"],
            ondelete="RESTRICT",
            name="fk_paragraphs_section_same_doc",
        ),
        CheckConstraint("display_order >= 0", name="display_order_non_negative"),
        CheckConstraint("char_length(text) > 0", name="text_non_empty"),
        Index("ix_paragraphs_document_page_id", "document_page_id"),
        Index("ix_paragraphs_section_id", "section_id"),
        Index("ix_paragraphs_source_document_id", "source_document_id"),
        Index("ix_paragraphs_page_display_order", "document_page_id", "display_order"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_page_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    section_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    paragraph_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)

    document_page: Mapped[DocumentPage] = relationship(
        "DocumentPage",
        foreign_keys="[Paragraph.document_page_id, Paragraph.source_document_id]",
    )
    section: Mapped[Section | None] = relationship(
        "Section",
        foreign_keys="[Paragraph.section_id, Paragraph.source_document_id]",
        overlaps="document_page",
    )

    @validates("display_order")
    def _validate_display_order(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("display_order must be a non-negative integer.")
        return value

    @validates("text")
    def _validate_text_verbatim(self, _key: str, value: str) -> str:
        # Preserve original extracted text verbatim (never normalize or strip whitespace).
        if not isinstance(value, str) or not value.strip():
            raise ValueError("text must be a non-empty string.")
        return value

    @validates("document_page")
    def _validate_document_page(self, _key: str, value: DocumentPage) -> DocumentPage:
        if (
            self.source_document_id is not None
            and value.source_document_id is not None
            and value.source_document_id != self.source_document_id
        ):
            raise ValueError("Paragraph page and section must belong to the same source document.")
        if self.source_document_id is None and value.source_document_id is not None:
            self.source_document_id = value.source_document_id
        return value

    @validates("section")
    def _validate_section(self, _key: str, value: Section | None) -> Section | None:
        if value is not None:
            if (
                self.source_document_id is not None
                and value.source_document_id is not None
                and value.source_document_id != self.source_document_id
            ):
                raise ValueError(
                    "Paragraph section and page must belong to the same source document."
                )
            if self.source_document_id is None and value.source_document_id is not None:
                self.source_document_id = value.source_document_id
        return value

    def __repr__(self) -> str:
        return (
            f"Paragraph(id={self.id!r}, document_page_id={self.document_page_id!r}, "
            f"section_id={self.section_id!r}, display_order={self.display_order!r})"
        )
