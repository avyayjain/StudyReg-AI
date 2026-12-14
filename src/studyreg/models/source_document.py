"""ORM model for original and supplementary PDF documents tied to a regulation version."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import (
    SUPPORTED_LANGUAGES,
    DocumentType,
    ProcessingStatus,
)
from studyreg.models.validators import validate_sha256_checksum, validate_storage_key

if TYPE_CHECKING:
    from studyreg.models.document_page import DocumentPage
    from studyreg.models.regulation_version import RegulationVersion


class SourceDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An immutable PDF artifact (original, translation, appendix, or supplementary)."""

    __tablename__ = "source_documents"
    __table_args__ = (
        UniqueConstraint("storage_key", name="uq_source_documents_storage_key"),
        UniqueConstraint(
            "regulation_version_id",
            "sha256_checksum",
            name="uq_source_documents_version_checksum",
        ),
        CheckConstraint(
            "char_length(sha256_checksum) = 64 AND sha256_checksum ~ '^[0-9a-f]{64}$'",
            name="sha256_hex",
        ),
        CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="page_count_non_negative",
        ),
        CheckConstraint(
            "char_length(language) >= 2 AND language = lower(language)",
            name="language_format",
        ),
        CheckConstraint(
            "document_type IN ('original', 'translation', 'appendix', 'supplementary')",
            name="document_type_valid",
        ),
        CheckConstraint(
            "processing_status IN ('pending', 'processing', 'completed', 'partial', 'failed')",
            name="processing_status_valid",
        ),
        CheckConstraint(
            "char_length(storage_key) > 0 "
            "AND storage_key !~ '(^[[:space:]]|[[:space:]]$)' "
            "AND storage_key !~ '[[:cntrl:]]' "
            "AND storage_key !~ '\\\\' "
            "AND storage_key !~ '^[A-Za-z]:' "
            "AND storage_key !~ '(^/|/$|//)' "
            "AND storage_key !~ '(^|/)\\.\\.?(/|$)'",
            name="storage_key_safe",
        ),
        Index("ix_source_documents_regulation_version_id", "regulation_version_id"),
        Index("ix_source_documents_processing_status", "processing_status"),
        Index("ix_source_documents_language", "language"),
        Index("ix_source_documents_sha256_checksum", "sha256_checksum"),
    )

    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulation_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    processing_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ProcessingStatus.PENDING.value,
        server_default=ProcessingStatus.PENDING.value,
    )

    regulation_version: Mapped[RegulationVersion] = relationship(
        "RegulationVersion",
        back_populates="source_documents",
    )
    pages: Mapped[list[DocumentPage]] = relationship(
        "DocumentPage",
        back_populates="source_document",
        passive_deletes=True,
    )

    @validates("language")
    def _validate_language(self, _key: str, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("language must be a string.")
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_LANGUAGES:
            allowed = ", ".join(sorted(SUPPORTED_LANGUAGES))
            raise ValueError(f"Unsupported language {value!r}; expected one of: {allowed}.")
        return normalized

    @validates("document_type")
    def _validate_document_type(self, _key: str, value: str | DocumentType) -> str:
        return DocumentType(value).value

    @validates("processing_status")
    def _validate_processing_status(self, _key: str, value: str | ProcessingStatus) -> str:
        return ProcessingStatus(value).value

    @validates("storage_key")
    def _validate_storage_key(self, _key: str, value: str) -> str:
        return validate_storage_key(value)

    @validates("sha256_checksum")
    def _validate_sha256(self, _key: str, value: str) -> str:
        return validate_sha256_checksum(value)

    @validates("page_count")
    def _validate_page_count(self, _key: str, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("page_count cannot be negative.")
        return value

    @validates("original_filename")
    def _validate_original_filename(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("original_filename must be a non-empty string.")
        return value.strip()

    def __repr__(self) -> str:
        return (
            f"SourceDocument(id={self.id!r}, language={self.language!r}, "
            f"document_type={self.document_type!r}, status={self.processing_status!r})"
        )
