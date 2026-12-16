"""ORM model tracking document ingestion execution attempts and lifecycle state."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import IngestionJobStatus, IngestionJobType
from studyreg.models.validators import sanitize_error_message, validate_optional_worker_id

if TYPE_CHECKING:
    from studyreg.models.ingestion_event import IngestionEvent
    from studyreg.models.source_document import SourceDocument


class IngestionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a single ingestion execution attempt for a SourceDocument."""

    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        UniqueConstraint(
            "source_document_id",
            "attempt_number",
            name="uq_ingestion_jobs_doc_attempt",
        ),
        UniqueConstraint(
            "id",
            "source_document_id",
            name="uq_ingestion_jobs_id_source_doc",
        ),
        CheckConstraint(
            "job_type IN ('initial_ingestion', 'reingestion', 'preview_repair')",
            name="job_type_valid",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint("attempt_number > 0", name="attempt_number_positive"),
        CheckConstraint(
            "status NOT IN ('completed', 'failed') OR completed_at IS NOT NULL",
            name="terminal_requires_completed_at",
        ),
        CheckConstraint(
            "started_at IS NULL OR completed_at IS NULL OR completed_at >= started_at",
            name="completion_not_before_start",
        ),
        CheckConstraint(
            "worker_id IS NULL OR char_length(btrim(worker_id)) > 0",
            name="worker_id_non_blank",
        ),
        Index("ix_ingestion_jobs_source_document_id", "source_document_id"),
        Index("ix_ingestion_jobs_status", "status"),
        Index("ix_ingestion_jobs_status_lease_expires", "status", "lease_expires_at"),
        Index(
            "uq_ingestion_jobs_one_active_per_doc",
            "source_document_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
    )

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.source_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    job_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=IngestionJobType.INITIAL_INGESTION.value,
        server_default=text("'initial_ingestion'"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=IngestionJobStatus.PENDING.value,
        server_default=IngestionJobStatus.PENDING.value,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sanitized_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempt_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    source_document: Mapped[SourceDocument] = relationship(
        "SourceDocument",
        foreign_keys="[IngestionJob.source_document_id]",
    )
    events: Mapped[list[IngestionEvent]] = relationship(
        "IngestionEvent",
        back_populates="ingestion_job",
        passive_deletes=True,
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("job_type", IngestionJobType.INITIAL_INGESTION.value)
        kwargs.setdefault("status", IngestionJobStatus.PENDING.value)
        kwargs.setdefault("attempt_number", 1)
        super().__init__(**kwargs)
        self.validate_lifecycle()

    def validate_lifecycle(self) -> None:
        """Enforce terminal timestamp and chronological ordering invariants."""
        if (
            self.status
            in {
                IngestionJobStatus.COMPLETED.value,
                IngestionJobStatus.FAILED.value,
            }
            and self.completed_at is None
        ):
            raise ValueError(f"IngestionJob with status {self.status!r} requires completed_at.")
        if (
            self.started_at is not None
            and self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError("completed_at cannot be earlier than started_at.")

    @validates("job_type")
    def _validate_job_type(self, _key: str, value: str | IngestionJobType) -> str:
        return IngestionJobType(value).value

    @validates("status")
    def _validate_status(self, _key: str, value: str | IngestionJobStatus) -> str:
        return IngestionJobStatus(value).value

    @validates("attempt_number")
    def _validate_attempt_number(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("attempt_number must be a positive integer.")
        return value

    @validates("worker_id")
    def _validate_worker_id(self, _key: str, value: str | None) -> str | None:
        return validate_optional_worker_id(value)

    @validates("sanitized_error_message")
    def _validate_sanitized_error_message(self, _key: str, value: str | None) -> str | None:
        return sanitize_error_message(value, max_length=500)

    def __repr__(self) -> str:
        return (
            f"IngestionJob(id={self.id!r}, source_document_id={self.source_document_id!r}, "
            f"status={self.status!r}, attempt={self.attempt_number!r})"
        )
