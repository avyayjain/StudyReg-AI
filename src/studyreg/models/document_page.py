"""ORM model for extracted per-page records of a source PDF document."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import ExtractionMethod

if TYPE_CHECKING:
    from studyreg.models.source_document import SourceDocument


class DocumentPage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a single 1-based page from a SourceDocument and its extraction state."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint(
            "source_document_id",
            "page_number",
            name="uq_document_pages_doc_id_page_num",
        ),
        UniqueConstraint(
            "id",
            "source_document_id",
            name="uq_document_pages_id_source_doc",
        ),
        CheckConstraint("page_number > 0", name="page_number_positive"),
        CheckConstraint(
            "extraction_method IN ('native_text', 'ocr', 'mixed', 'pending')",
            name="extraction_method_valid",
        ),
        Index("ix_document_pages_source_document_id", "source_document_id"),
        Index("ix_document_pages_extraction_method", "extraction_method"),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.source_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_method: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ExtractionMethod.PENDING.value,
        server_default=ExtractionMethod.PENDING.value,
    )
    extraction_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    source_document: Mapped[SourceDocument] = relationship(
        "SourceDocument",
        back_populates="pages",
    )

    @validates("page_number")
    def _validate_page_number(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("page_number must be greater than zero.")
        return value

    @validates("extraction_method")
    def _validate_extraction_method(self, _key: str, value: str | ExtractionMethod) -> str:
        return ExtractionMethod(value).value

    def __repr__(self) -> str:
        return (
            f"DocumentPage(id={self.id!r}, source_document_id={self.source_document_id!r}, "
            f"page_number={self.page_number!r}, method={self.extraction_method!r})"
        )
