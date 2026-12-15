"""ORM model for append-only ingestion pipeline audit events."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import IngestionEventStatus, IngestionEventType
from studyreg.models.validators import sanitize_error_message, sanitize_event_metadata

if TYPE_CHECKING:
    from studyreg.models.ingestion_job import IngestionJob


class IngestionEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Append-only audit record for a single stage inside an IngestionJob."""

    __tablename__ = "ingestion_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('file_validation', 'page_extraction', 'ocr', "
            "'structure_extraction', 'chunk_generation', 'completed', 'failed', "
            "'reconciliation', 'preview_repair')",
            name="event_type_valid",
        ),
        CheckConstraint(
            "event_status IN ('started', 'succeeded', 'warning', 'failed', 'skipped')",
            name="event_status_valid",
        ),
        Index("ix_ingestion_events_ingestion_job_id", "ingestion_job_id"),
        Index("ix_ingestion_events_event_type", "event_type"),
        Index("ix_ingestion_events_created_at", "created_at"),
        Index("ix_ingestion_events_job_created_at", "ingestion_job_id", "created_at"),
    )

    ingestion_job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.ingestion_jobs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    event_status: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Column name is 'metadata'; Python attribute avoids colliding with Base.metadata.
    event_metadata: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)

    ingestion_job: Mapped[IngestionJob] = relationship("IngestionJob", back_populates="events")

    @validates("event_type")
    def _validate_event_type(self, _key: str, value: str | IngestionEventType) -> str:
        return IngestionEventType(value).value

    @validates("event_status")
    def _validate_event_status(self, _key: str, value: str | IngestionEventStatus) -> str:
        return IngestionEventStatus(value).value

    @validates("message")
    def _validate_message(self, _key: str, value: str | None) -> str | None:
        return sanitize_error_message(value, max_length=500)

    @validates("event_metadata")
    def _validate_event_metadata(
        self, _key: str, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return sanitize_event_metadata(value)

    def __repr__(self) -> str:
        return (
            f"IngestionEvent(id={self.id!r}, ingestion_job_id={self.ingestion_job_id!r}, "
            f"event_type={self.event_type!r}, event_status={self.event_status!r})"
        )
