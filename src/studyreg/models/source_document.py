"""ORM model for original and supplementary PDF documents tied to a regulation version."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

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
from studyreg.models.enums import (
    SUPPORTED_LANGUAGES,
    DocumentType,
    ProcessingStatus,
)
from studyreg.models.validators import (
    build_storage_key_check_sql,
    validate_sha256_checksum,
    validate_storage_key,
)

if TYPE_CHECKING:
    from studyreg.models.document_page import DocumentPage
    from studyreg.models.ingestion_job import IngestionJob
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
            "processing_status IN ('pending', 'processing', 'completed', "
            "'partial', 'degraded', 'failed')",
            name="processing_status_valid",
        ),
        CheckConstraint(
            build_storage_key_check_sql("storage_key"),
            name="storage_key_safe",
        ),
        CheckConstraint(
            "last_committed_status IS NULL OR last_committed_status IN ('completed', 'partial')",
            name="last_committed_status_valid",
        ),
        CheckConstraint(
            "active_preview_generation IS NULL OR ("
            "char_length(btrim(active_preview_generation)) BETWEEN 1 AND 64 "
            "AND active_preview_generation = btrim(active_preview_generation) "
            "AND active_preview_generation NOT IN ('.', '..') "
            "AND active_preview_generation !~ '[\\\\/:[:space:][:cntrl:]]'"
            ")",
            name="active_preview_generation_safe",
        ),
        CheckConstraint(
            "(active_ingestion_job_id IS NULL AND last_committed_status IS NULL "
            "AND active_preview_generation IS NULL) OR "
            "(active_ingestion_job_id IS NOT NULL AND last_committed_status IS NOT NULL "
            "AND active_preview_generation IS NOT NULL)",
            name="committed_pointers_all_or_none",
        ),
        ForeignKeyConstraint(
            ["active_ingestion_job_id", "id"],
            ["studyreg.ingestion_jobs.id", "studyreg.ingestion_jobs.source_document_id"],
            ondelete="RESTRICT",
            name="fk_source_documents_active_job_same_doc",
            use_alter=True,
        ),
        Index("ix_source_documents_regulation_version_id", "regulation_version_id"),
        Index("ix_source_documents_processing_status", "processing_status"),
        Index("ix_source_documents_language", "language"),
        Index("ix_source_documents_sha256_checksum", "sha256_checksum"),
        Index("ix_source_documents_active_ingestion_job_id", "active_ingestion_job_id"),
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
    active_ingestion_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    last_committed_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    active_preview_generation: Mapped[str | None] = mapped_column(String(64), nullable=True)

    regulation_version: Mapped[RegulationVersion] = relationship(
        "RegulationVersion",
        back_populates="source_documents",
    )
    pages: Mapped[list[DocumentPage]] = relationship(
        "DocumentPage",
        back_populates="source_document",
        passive_deletes=True,
    )
    active_ingestion_job: Mapped[IngestionJob | None] = relationship(
        "IngestionJob",
        foreign_keys="[SourceDocument.active_ingestion_job_id, SourceDocument.id]",
        post_update=True,
        overlaps="source_document",
    )

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.validate_committed_pointers()

    def validate_committed_pointers(self) -> None:
        """Ensure committed-corpus pointer trio is either all populated or all NULL."""
        values = (
            self.active_ingestion_job_id,
            self.last_committed_status,
            self.active_preview_generation,
        )
        if any(v is not None for v in values) and any(v is None for v in values):
            raise ValueError(
                "active_ingestion_job_id, last_committed_status, and active_preview_generation "
                "must be either all set or all None."
            )

    @validates("last_committed_status")
    def _validate_last_committed_status(
        self,
        _key: str,
        value: str | ProcessingStatus | None,
    ) -> str | None:
        if value is None:
            return None
        normalized = ProcessingStatus(value).value
        if normalized not in {ProcessingStatus.COMPLETED.value, ProcessingStatus.PARTIAL.value}:
            raise ValueError("last_committed_status must be 'completed' or 'partial'.")
        return normalized

    @validates("active_preview_generation")
    def _validate_active_preview_generation(
        self,
        _key: str,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("active_preview_generation must be a string.")
        if (
            not value
            or value != value.strip()
            or len(value) > 64
            or value in {".", ".."}
            or any(
                ch in {"/", "\\", ":"} or ch.isspace() or ord(ch) < 32 or ord(ch) == 127
                for ch in value
            )
        ):
            raise ValueError("active_preview_generation contains invalid characters.")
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
