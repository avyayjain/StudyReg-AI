"""ORM mapping table linking retrieval chunks back to exact paragraph/table sources."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import ChunkElementType

if TYPE_CHECKING:
    from studyreg.models.chunk import Chunk
    from studyreg.models.paragraph import Paragraph
    from studyreg.models.table import Table


class ChunkElement(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Provenance bridge mapping a Chunk to a Paragraph or Table in the same document."""

    __tablename__ = "chunk_elements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["chunk_id", "source_document_id"],
            ["studyreg.chunks.id", "studyreg.chunks.source_document_id"],
            ondelete="RESTRICT",
            name="fk_chunk_elements_chunk_same_doc",
        ),
        ForeignKeyConstraint(
            ["paragraph_id", "source_document_id"],
            ["studyreg.paragraphs.id", "studyreg.paragraphs.source_document_id"],
            ondelete="RESTRICT",
            name="fk_chunk_elements_paragraph_same_doc",
        ),
        ForeignKeyConstraint(
            ["table_id", "source_document_id"],
            ["studyreg.document_tables.id", "studyreg.document_tables.source_document_id"],
            ondelete="RESTRICT",
            name="fk_chunk_elements_table_same_doc",
        ),
        CheckConstraint(
            "element_type IN ('paragraph', 'table')",
            name="element_type_valid",
        ),
        CheckConstraint(
            "(element_type = 'paragraph' AND paragraph_id IS NOT NULL AND table_id IS NULL) "
            "OR (element_type = 'table' AND table_id IS NOT NULL AND paragraph_id IS NULL)",
            name="exactly_one_source_element",
        ),
        CheckConstraint("element_order >= 0", name="element_order_non_negative"),
        UniqueConstraint("chunk_id", "element_order", name="uq_chunk_elements_chunk_order"),
        Index(
            "uq_chunk_elements_chunk_paragraph",
            "chunk_id",
            "paragraph_id",
            unique=True,
            postgresql_where=text("paragraph_id IS NOT NULL"),
        ),
        Index(
            "uq_chunk_elements_chunk_table",
            "chunk_id",
            "table_id",
            unique=True,
            postgresql_where=text("table_id IS NOT NULL"),
        ),
        Index("ix_chunk_elements_chunk_id", "chunk_id"),
        Index("ix_chunk_elements_paragraph_id", "paragraph_id"),
        Index("ix_chunk_elements_table_id", "table_id"),
        Index("ix_chunk_elements_source_document_id", "source_document_id"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    chunk_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    element_type: Mapped[str] = mapped_column(String(32), nullable=False)
    paragraph_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    element_order: Mapped[int] = mapped_column(Integer, nullable=False)

    chunk: Mapped[Chunk] = relationship(
        "Chunk",
        back_populates="elements",
        foreign_keys="[ChunkElement.chunk_id, ChunkElement.source_document_id]",
    )
    paragraph: Mapped[Paragraph | None] = relationship(
        "Paragraph",
        foreign_keys="[ChunkElement.paragraph_id, ChunkElement.source_document_id]",
        overlaps="chunk,elements",
    )
    table: Mapped[Table | None] = relationship(
        "Table",
        foreign_keys="[ChunkElement.table_id, ChunkElement.source_document_id]",
        overlaps="chunk,elements,paragraph",
    )

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.validate_source_mapping()

    def validate_source_mapping(self) -> None:
        """Enforce the exactly-one-source-element invariant in Python."""
        has_paragraph = self.paragraph_id is not None or self.paragraph is not None
        has_table = self.table_id is not None or self.table is not None

        if self.element_type == ChunkElementType.PARAGRAPH.value:
            if not has_paragraph or has_table:
                raise ValueError(
                    "Paragraph mapping requires paragraph/paragraph_id and forbids table/table_id."
                )
        elif self.element_type == ChunkElementType.TABLE.value:
            if not has_table or has_paragraph:
                raise ValueError(
                    "Table mapping requires table/table_id and forbids paragraph/paragraph_id."
                )
        else:
            raise ValueError(f"Unsupported element_type: {self.element_type!r}")

    @validates("element_type")
    def _validate_element_type(self, _key: str, value: str | ChunkElementType) -> str:
        return ChunkElementType(value).value

    @validates("element_order")
    def _validate_element_order(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("element_order must be a non-negative integer.")
        return value

    def _sync_or_check_document_id(self, doc_id: uuid.UUID | None, label: str) -> None:
        if doc_id is None:
            return
        if self.source_document_id is not None and self.source_document_id != doc_id:
            raise ValueError(
                f"ChunkElement {label} must belong to the same source document as the chunk."
            )
        if self.source_document_id is None:
            self.source_document_id = doc_id

    @validates("chunk")
    def _validate_chunk(self, _key: str, value: Chunk) -> Chunk:
        self._sync_or_check_document_id(value.source_document_id, "chunk")
        return value

    @validates("paragraph")
    def _validate_paragraph(self, _key: str, value: Paragraph | None) -> Paragraph | None:
        if value is not None:
            self._sync_or_check_document_id(value.source_document_id, "paragraph")
        return value

    @validates("table")
    def _validate_table(self, _key: str, value: Table | None) -> Table | None:
        if value is not None:
            self._sync_or_check_document_id(value.source_document_id, "table")
        return value

    def __repr__(self) -> str:
        return (
            f"ChunkElement(id={self.id!r}, chunk_id={self.chunk_id!r}, "
            f"element_type={self.element_type!r}, order={self.element_order!r})"
        )
