"""ORM model for retrieval chunks linked to source documents and optional sections."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import SUPPORTED_LANGUAGES

if TYPE_CHECKING:
    from studyreg.models.chunk_element import ChunkElement
    from studyreg.models.chunk_embedding import ChunkEmbedding
    from studyreg.models.section import Section
    from studyreg.models.source_document import SourceDocument


class Chunk(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Normalized retrieval text unit spanning one or more source document elements."""

    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("id", "source_document_id", name="uq_chunks_id_source_doc"),
        UniqueConstraint(
            "source_document_id",
            "chunk_index",
            name="uq_chunks_doc_id_chunk_index",
        ),
        ForeignKeyConstraint(
            ["section_id", "source_document_id"],
            ["studyreg.sections.id", "studyreg.sections.source_document_id"],
            ondelete="RESTRICT",
            name="fk_chunks_section_same_doc",
        ),
        CheckConstraint("char_length(btrim(content)) > 0", name="content_non_empty"),
        CheckConstraint("page_start > 0 AND page_end >= page_start", name="page_range_valid"),
        CheckConstraint("chunk_index >= 0", name="chunk_index_non_negative"),
        CheckConstraint("token_count IS NULL OR token_count >= 0", name="token_count_non_negative"),
        CheckConstraint(
            "char_length(language) >= 2 AND language = lower(language)",
            name="language_format",
        ),
        Index("ix_chunks_source_document_id", "source_document_id"),
        Index("ix_chunks_section_id", "section_id"),
        Index("ix_chunks_language", "language"),
        Index("ix_chunks_page_range", "source_document_id", "page_start", "page_end"),
        Index("ix_chunks_search_vector_de", "search_vector_de", postgresql_using="gin"),
        Index("ix_chunks_search_vector_en", "search_vector_en", postgresql_using="gin"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.source_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    section_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_start: Mapped[int] = mapped_column(Integer, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_metadata: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)
    search_vector_de: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('german'::regconfig, content)", persisted=True),
        nullable=False,
    )
    search_vector_en: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, content)", persisted=True),
        nullable=False,
    )

    source_document: Mapped[SourceDocument] = relationship(
        "SourceDocument",
        foreign_keys="[Chunk.source_document_id]",
    )
    section: Mapped[Section | None] = relationship(
        "Section",
        foreign_keys="[Chunk.section_id, Chunk.source_document_id]",
        overlaps="source_document",
    )
    elements: Mapped[list[ChunkElement]] = relationship(
        "ChunkElement",
        back_populates="chunk",
        foreign_keys="[ChunkElement.chunk_id, ChunkElement.source_document_id]",
        passive_deletes=True,
    )
    embeddings: Mapped[list[ChunkEmbedding]] = relationship(
        "ChunkEmbedding",
        back_populates="chunk",
        passive_deletes=True,
    )

    @validates("content")
    def _validate_content(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Chunk content must be a non-empty string.")
        return value

    @validates("language")
    def _validate_language(self, _key: str, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("language must be a string.")
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_LANGUAGES:
            allowed = ", ".join(sorted(SUPPORTED_LANGUAGES))
            raise ValueError(f"Unsupported language {value!r}; expected one of: {allowed}.")
        return normalized

    @validates("chunk_index")
    def _validate_chunk_index(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("chunk_index must be a non-negative integer.")
        return value

    @validates("token_count")
    def _validate_token_count(self, _key: str, value: int | None) -> int | None:
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 0
        ):
            raise ValueError("token_count cannot be negative.")
        return value

    @validates("page_start")
    def _validate_page_start(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("page_start must be greater than zero.")
        if self.page_end is not None and self.page_end < value:
            raise ValueError("page_end must be greater than or equal to page_start.")
        return value

    @validates("page_end")
    def _validate_page_end(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("page_end must be greater than zero.")
        if self.page_start is not None and value < self.page_start:
            raise ValueError("page_end must be greater than or equal to page_start.")
        return value

    @validates("source_document")
    def _validate_source_document(self, _key: str, value: SourceDocument) -> SourceDocument:
        if (
            self.section is not None
            and self.section.source_document_id is not None
            and value.id is not None
            and value.id != self.section.source_document_id
        ):
            raise ValueError("Chunk section must belong to the same source document.")
        return value

    @validates("section")
    def _validate_section(self, _key: str, value: Section | None) -> Section | None:
        if value is not None:
            if (
                self.source_document_id is not None
                and value.source_document_id is not None
                and value.source_document_id != self.source_document_id
            ):
                raise ValueError("Chunk section must belong to the same source document.")
            if self.source_document_id is None and value.source_document_id is not None:
                self.source_document_id = value.source_document_id
        return value

    def __repr__(self) -> str:
        return (
            f"Chunk(id={self.id!r}, source_document_id={self.source_document_id!r}, "
            f"chunk_index={self.chunk_index!r}, pages={self.page_start}-{self.page_end})"
        )
