"""ORM model for structured and Markdown representations of extracted PDF tables."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.validators import validate_table_structured_data

if TYPE_CHECKING:
    from studyreg.models.document_page import DocumentPage
    from studyreg.models.section import Section


class Table(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a PDF table preserving structured cells/spans and Markdown text."""

    __tablename__ = "document_tables"
    __table_args__ = (
        UniqueConstraint("id", "source_document_id", name="uq_document_tables_id_source_doc"),
        ForeignKeyConstraint(
            ["document_page_id", "source_document_id"],
            ["studyreg.document_pages.id", "studyreg.document_pages.source_document_id"],
            ondelete="RESTRICT",
            name="fk_document_tables_page_same_doc",
        ),
        ForeignKeyConstraint(
            ["section_id", "source_document_id"],
            ["studyreg.sections.id", "studyreg.sections.source_document_id"],
            ondelete="RESTRICT",
            name="fk_document_tables_section_same_doc",
        ),
        CheckConstraint("char_length(markdown_text) > 0", name="markdown_text_non_empty"),
        Index("ix_document_tables_document_page_id", "document_page_id"),
        Index("ix_document_tables_section_id", "section_id"),
        Index("ix_document_tables_source_document_id", "source_document_id"),
        Index("ix_document_tables_table_number", "table_number"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_page_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    section_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    table_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(500), nullable=True)
    structured_data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    markdown_text: Mapped[str] = mapped_column(Text, nullable=False)
    extraction_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    document_page: Mapped[DocumentPage] = relationship(
        "DocumentPage",
        foreign_keys="[Table.document_page_id, Table.source_document_id]",
    )
    section: Mapped[Section | None] = relationship(
        "Section",
        foreign_keys="[Table.section_id, Table.source_document_id]",
        overlaps="document_page",
    )

    @validates("structured_data")
    def _validate_structured_data(self, _key: str, value: dict[str, Any]) -> dict[str, Any]:
        return validate_table_structured_data(value)

    @validates("markdown_text")
    def _validate_markdown_text(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("markdown_text must be a non-empty string.")
        return value

    @validates("document_page")
    def _validate_document_page(self, _key: str, value: DocumentPage) -> DocumentPage:
        if (
            self.source_document_id is not None
            and value.source_document_id is not None
            and value.source_document_id != self.source_document_id
        ):
            raise ValueError("Table page and section must belong to the same source document.")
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
                raise ValueError("Table section and page must belong to the same source document.")
            if self.source_document_id is None and value.source_document_id is not None:
                self.source_document_id = value.source_document_id
        return value

    def __repr__(self) -> str:
        return (
            f"Table(id={self.id!r}, document_page_id={self.document_page_id!r}, "
            f"table_number={self.table_number!r})"
        )
