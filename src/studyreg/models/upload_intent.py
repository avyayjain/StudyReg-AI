"""ORM model for durable pre-registration PDF upload intents and crash recovery."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import UploadIntentStatus
from studyreg.models.validators import (
    build_storage_key_check_sql,
    validate_optional_worker_id,
    validate_sha256_checksum,
    validate_storage_key,
)

if TYPE_CHECKING:
    from studyreg.models.regulation_version import RegulationVersion


class UploadIntent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable intent written before promoting an uploaded PDF into permanent storage."""

    __tablename__ = "upload_intents"
    __table_args__ = (
        UniqueConstraint("source_document_id", name="uq_upload_intents_source_document_id"),
        UniqueConstraint("target_storage_key", name="uq_upload_intents_target_storage_key"),
        CheckConstraint(
            "status IN ('promoting', 'registered', 'cleanup_pending', 'cleaned', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "expected_sha256 ~ '^[0-9a-f]{64}$'",
            name="expected_sha256_hex",
        ),
        CheckConstraint(
            build_storage_key_check_sql("target_storage_key"),
            name="target_storage_key_safe",
        ),
        CheckConstraint(
            "worker_id IS NULL OR char_length(btrim(worker_id)) > 0",
            name="worker_id_non_blank",
        ),
        Index("ix_upload_intents_regulation_version_id", "regulation_version_id"),
        Index("ix_upload_intents_status_lease_expires", "status", "lease_expires_at"),
    )

    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulation_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Committed prior to SourceDocument creation (Step 5 before Transaction A), so no FK here.
    source_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    expected_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=UploadIntentStatus.PROMOTING.value,
        server_default=text("'promoting'"),
    )
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    regulation_version: Mapped[RegulationVersion] = relationship(
        "RegulationVersion",
        back_populates="upload_intents",
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("status", UploadIntentStatus.PROMOTING.value)
        super().__init__(**kwargs)

    @validates("target_storage_key")
    def _validate_target_storage_key(self, _key: str, value: str) -> str:
        return validate_storage_key(value)

    @validates("expected_sha256")
    def _validate_expected_sha256(self, _key: str, value: str) -> str:
        return validate_sha256_checksum(value)

    @validates("status")
    def _validate_status(self, _key: str, value: str | UploadIntentStatus) -> str:
        return UploadIntentStatus(value).value

    @validates("worker_id")
    def _validate_worker_id(self, _key: str, value: str | None) -> str | None:
        return validate_optional_worker_id(value)

    def __repr__(self) -> str:
        return (
            f"UploadIntent(id={self.id!r}, source_document_id={self.source_document_id!r}, "
            f"status={self.status!r})"
        )
