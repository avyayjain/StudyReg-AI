"""ORM model for append-only, secret-free security audit logs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, UUIDPrimaryKeyMixin
from studyreg.models.enums import AuditActorType, AuditOutcome
from studyreg.models.validators import sanitize_event_metadata

if TYPE_CHECKING:
    from studyreg.models.institution import Institution
    from studyreg.models.study_program import StudyProgram
    from studyreg.models.user import User

_ALLOWED_ACTOR_TYPES = frozenset(actor.value for actor in AuditActorType)
_ALLOWED_OUTCOMES = frozenset(outcome.value for outcome in AuditOutcome)


class SecurityAuditLog(UUIDPrimaryKeyMixin, Base):
    """Immutable security audit trail isolating human and system actors."""

    __tablename__ = "security_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('human_user', 'worker_service', 'reconciler_job', 'break_glass_token')",
            name="actor_type_valid",
        ),
        CheckConstraint(
            "(actor_type = 'human_user' "
            "AND actor_user_id IS NOT NULL "
            "AND actor_identifier IS NULL) "
            "OR ("
            "actor_type IN ('worker_service', 'reconciler_job', 'break_glass_token') "
            "AND actor_user_id IS NULL "
            "AND actor_identifier IS NOT NULL "
            "AND char_length(btrim(actor_identifier)) > 0"
            ")",
            name="actor_identity_consistent",
        ),
        CheckConstraint("char_length(btrim(action)) BETWEEN 1 AND 100", name="action_non_empty"),
        CheckConstraint(
            "char_length(btrim(resource_type)) BETWEEN 1 AND 64",
            name="resource_type_non_empty",
        ),
        CheckConstraint("outcome IN ('succeeded', 'denied', 'failed')", name="outcome_valid"),
        CheckConstraint(
            "request_id IS NULL OR char_length(btrim(request_id)) BETWEEN 1 AND 128",
            name="request_id_non_empty",
        ),
        CheckConstraint("jsonb_typeof(metadata) = 'object'", name="metadata_is_object"),
        Index("ix_security_audit_logs_occurred_at", "occurred_at"),
        Index("ix_security_audit_logs_actor_type_occurred", "actor_type", "occurred_at"),
        Index("ix_security_audit_logs_actor_user_occurred", "actor_user_id", "occurred_at"),
        Index("ix_security_audit_logs_action_occurred", "action", "occurred_at"),
        Index("ix_security_audit_logs_institution_occurred", "institution_id", "occurred_at"),
        Index("ix_security_audit_logs_program_occurred", "study_program_id", "occurred_at"),
    )

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    actor_identifier: Mapped[str | None] = mapped_column(String(255), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.institutions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    study_program_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.study_programs.id", ondelete="RESTRICT"),
        nullable=True,
    )
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    audit_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    actor_user: Mapped[User | None] = relationship(
        "User",
        foreign_keys="[SecurityAuditLog.actor_user_id]",
    )
    institution: Mapped[Institution | None] = relationship(
        "Institution",
        foreign_keys="[SecurityAuditLog.institution_id]",
    )
    study_program: Mapped[StudyProgram | None] = relationship(
        "StudyProgram",
        foreign_keys="[SecurityAuditLog.study_program_id]",
    )

    @validates("actor_type")
    def _validate_actor_type(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or value.strip() not in _ALLOWED_ACTOR_TYPES:
            raise ValueError(f"Unsupported audit actor_type: {value!r}.")
        return value.strip()

    @validates("outcome")
    def _validate_outcome(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or value.strip() not in _ALLOWED_OUTCOMES:
            raise ValueError(f"Unsupported audit outcome: {value!r}.")
        return value.strip()

    @validates("action", "resource_type")
    def _validate_required_labels(self, key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string.")
        return value.strip()

    @validates("actor_identifier")
    def _validate_actor_identifier(self, _key: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("actor_identifier must be None or a non-empty string.")
        cleaned = value.strip()
        if len(cleaned) > 255:
            raise ValueError("actor_identifier must not exceed 255 characters.")
        return cleaned

    @validates("audit_metadata")
    def _validate_audit_metadata(self, _key: str, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("audit metadata must be a JSON object.")
        sanitized = sanitize_event_metadata(value)
        return sanitized if sanitized is not None else {}

    def __repr__(self) -> str:
        return (
            f"SecurityAuditLog(id={self.id!r}, actor_type={self.actor_type!r}, "
            f"action={self.action!r}, outcome={self.outcome!r})"
        )
