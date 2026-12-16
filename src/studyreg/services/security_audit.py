"""Central append-only security audit trail service."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from studyreg.models import AuditActorType, AuditOutcome, SecurityAuditLog
from studyreg.models.validators import sanitize_event_metadata
from studyreg.repositories import (
    ConstraintViolationError,
    ForeignKeyViolationError,
    RepositoryError,
    SecurityAuditLogRepository,
)
from studyreg.security import HumanPrincipal, scrub_pii
from studyreg.services.exceptions import AuditLoggingError

MAX_ACTION_LENGTH = 100
MAX_RESOURCE_TYPE_LENGTH = 64
MAX_ACTOR_IDENTIFIER_LENGTH = 255
MAX_REQUEST_ID_LENGTH = 128

# Explicit allowlist ensuring no tokens, PII, raw claims, or credentials ever reach PostgreSQL.
ALLOWED_AUDIT_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "applicability_scope",
        "conflict_reason",
        "count",
        "document_type",
        "error_code",
        "expires_at",
        "ingestion_job_id",
        "institution_id",
        "language",
        "new_expires_at",
        "new_role",
        "new_status",
        "previous_expires_at",
        "previous_role",
        "previous_status",
        "program_code",
        "promotion_status",
        "reason_code",
        "reconciled",
        "regulation_id",
        "regulation_version_id",
        "required_role",
        "role",
        "sha256_checksum",
        "size_bytes",
        "source",
        "source_document_id",
        "status",
        "study_program_id",
        "target_user_id",
    }
)


def _normalize_required_text(value: str, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuditLoggingError(f"{field_name} must be a non-empty string.")
    cleaned = scrub_pii(value.strip())
    if not cleaned or len(cleaned) > max_length:
        raise AuditLoggingError(
            f"{field_name} must be between 1 and {max_length} non-whitespace characters."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise AuditLoggingError(f"{field_name} must not contain control characters.")
    return cleaned


def _normalize_optional_request_id(request_id: str | None) -> str | None:
    if request_id is None:
        return None
    if not isinstance(request_id, str) or not request_id.strip():
        return None
    cleaned = scrub_pii(request_id.strip())
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise AuditLoggingError("request_id must not contain control characters.")
    if len(cleaned) > MAX_REQUEST_ID_LENGTH:
        cleaned = cleaned[:MAX_REQUEST_ID_LENGTH]
    return cleaned or None


def _normalize_metadata_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    if isinstance(value, str):
        return scrub_pii(value)
    if isinstance(value, (list, tuple)):
        return [_normalize_metadata_scalar(item) for item in value[:20]]
    return scrub_pii(str(value))


def build_safe_audit_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Filter and sanitize audit metadata down to safe operational keys and values."""
    if not metadata:
        return {}
    if not isinstance(metadata, Mapping):
        raise AuditLoggingError("audit metadata must be a mapping.")

    filtered: dict[str, Any] = {}
    for raw_key, raw_val in metadata.items():
        if not isinstance(raw_key, str):
            continue
        if raw_key not in ALLOWED_AUDIT_METADATA_KEYS:
            continue
        filtered[raw_key] = _normalize_metadata_scalar(raw_val)

    sanitized = sanitize_event_metadata(filtered)
    return sanitized if isinstance(sanitized, dict) else {}


@dataclass(frozen=True, slots=True)
class AuditActorContext:
    """Validated actor descriptor enforcing human vs non-human audit identity invariants."""

    actor_type: AuditActorType
    actor_user_id: uuid.UUID | None = None
    actor_identifier: str | None = None
    request_id: str | None = None

    def __post_init__(self) -> None:
        normalized_type = AuditActorType(self.actor_type)
        object.__setattr__(self, "actor_type", normalized_type)
        object.__setattr__(self, "request_id", _normalize_optional_request_id(self.request_id))

        if normalized_type == AuditActorType.HUMAN_USER:
            if not isinstance(self.actor_user_id, uuid.UUID):
                raise AuditLoggingError(
                    "Human audit events require actor_user_id UUID.",
                    error_code="INVALID_AUDIT_ACTOR",
                )
            if self.actor_identifier is not None:
                raise AuditLoggingError(
                    "Human audit events must not set actor_identifier.",
                    error_code="INVALID_AUDIT_ACTOR",
                )
        else:
            if self.actor_user_id is not None:
                raise AuditLoggingError(
                    "Non-human audit events must not set actor_user_id.",
                    error_code="INVALID_AUDIT_ACTOR",
                )
            if not isinstance(self.actor_identifier, str):
                raise AuditLoggingError(
                    "Non-human audit events require actor_identifier.",
                    error_code="INVALID_AUDIT_ACTOR",
                )
            cleaned_identifier = _normalize_required_text(
                self.actor_identifier,
                field_name="actor_identifier",
                max_length=MAX_ACTOR_IDENTIFIER_LENGTH,
            )
            object.__setattr__(self, "actor_identifier", cleaned_identifier)

    @classmethod
    def from_human_principal(
        cls,
        principal: HumanPrincipal,
        *,
        request_id: str | None = None,
    ) -> AuditActorContext:
        """Create a human actor context from a verified HumanPrincipal."""
        return cls(
            actor_type=AuditActorType.HUMAN_USER,
            actor_user_id=principal.user_id,
            actor_identifier=None,
            request_id=request_id,
        )

    @classmethod
    def for_worker(
        cls,
        worker_identifier: str,
        *,
        request_id: str | None = None,
    ) -> AuditActorContext:
        """Create a worker-service actor context."""
        return cls(
            actor_type=AuditActorType.WORKER_SERVICE,
            actor_identifier=worker_identifier,
            request_id=request_id,
        )

    @classmethod
    def for_reconciler(
        cls,
        reconciler_identifier: str,
        *,
        request_id: str | None = None,
    ) -> AuditActorContext:
        """Create a reconciler-job actor context."""
        return cls(
            actor_type=AuditActorType.RECONCILER_JOB,
            actor_identifier=reconciler_identifier,
            request_id=request_id,
        )

    @classmethod
    def for_break_glass(
        cls,
        token_label: str,
        *,
        request_id: str | None = None,
    ) -> AuditActorContext:
        """Create a break-glass token actor context using only a safe label (never raw tokens)."""
        return cls(
            actor_type=AuditActorType.BREAK_GLASS_TOKEN,
            actor_identifier=token_label,
            request_id=request_id,
        )


class SecurityAuditService:
    """Append-only application service for persisting and querying security audit logs.

    All write methods participate in the caller-owned SQLAlchemy transaction and
    never call `session.commit()` or `session.rollback()`.
    """

    def __init__(self, audit_repo: SecurityAuditLogRepository | None = None) -> None:
        self._audit_repo = audit_repo or SecurityAuditLogRepository()

    def record_event(
        self,
        session: Session,
        *,
        actor: AuditActorContext,
        action: str,
        resource_type: str,
        outcome: AuditOutcome | str,
        resource_id: uuid.UUID | None = None,
        institution_id: uuid.UUID | None = None,
        study_program_id: uuid.UUID | None = None,
        metadata: Mapping[str, Any] | None = None,
        occurred_at: datetime | None = None,
    ) -> SecurityAuditLog:
        """Append a sanitized SecurityAuditLog row in the active caller transaction."""
        if not isinstance(actor, AuditActorContext):
            raise AuditLoggingError(
                "actor must be an AuditActorContext.",
                error_code="INVALID_ACTOR",
            )

        cleaned_action = _normalize_required_text(
            action,
            field_name="action",
            max_length=MAX_ACTION_LENGTH,
        )
        cleaned_resource_type = _normalize_required_text(
            resource_type,
            field_name="resource_type",
            max_length=MAX_RESOURCE_TYPE_LENGTH,
        )

        try:
            normalized_outcome = AuditOutcome(outcome)
        except ValueError as exc:
            raise AuditLoggingError(
                "Unsupported audit outcome.",
                error_code="INVALID_AUDIT_OUTCOME",
            ) from exc

        if occurred_at is None:
            effective_occurred_at = datetime.now(UTC)
        else:
            if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
                raise AuditLoggingError("occurred_at must be timezone-aware.")
            effective_occurred_at = occurred_at.astimezone(UTC)

        safe_metadata = build_safe_audit_metadata(metadata)

        try:
            entry = SecurityAuditLog(
                occurred_at=effective_occurred_at,
                actor_type=actor.actor_type.value,
                actor_user_id=actor.actor_user_id,
                actor_identifier=actor.actor_identifier,
                action=cleaned_action,
                resource_type=cleaned_resource_type,
                resource_id=resource_id,
                institution_id=institution_id,
                study_program_id=study_program_id,
                outcome=normalized_outcome.value,
                request_id=actor.request_id,
                audit_metadata=safe_metadata,
            )
            return self._audit_repo.append(session, entry)
        except (
            ValueError,
            ForeignKeyViolationError,
            ConstraintViolationError,
            RepositoryError,
        ) as exc:
            raise AuditLoggingError(
                "Security audit entry failed persistence validation.",
                error_code=getattr(exc, "error_code", "AUDIT_PERSISTENCE_ERROR"),
            ) from exc

    def list_logs(
        self,
        session: Session,
        *,
        action: str | None = None,
        outcome: AuditOutcome | str | None = None,
        actor_type: AuditActorType | str | None = None,
        actor_user_id: uuid.UUID | None = None,
        resource_type: str | None = None,
        resource_id: uuid.UUID | None = None,
        institution_id: uuid.UUID | None = None,
        study_program_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SecurityAuditLog]:
        """List audit log records with validated filters and pagination."""
        try:
            return self._audit_repo.list_logs(
                session,
                action=action,
                outcome=outcome,
                actor_type=actor_type,
                actor_user_id=actor_user_id,
                resource_type=resource_type,
                resource_id=resource_id,
                institution_id=institution_id,
                study_program_id=study_program_id,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise AuditLoggingError(str(exc), error_code="INVALID_AUDIT_FILTER") from exc

    def count_logs(
        self,
        session: Session,
        *,
        action: str | None = None,
        outcome: AuditOutcome | str | None = None,
        actor_type: AuditActorType | str | None = None,
        actor_user_id: uuid.UUID | None = None,
        resource_type: str | None = None,
        resource_id: uuid.UUID | None = None,
        institution_id: uuid.UUID | None = None,
        study_program_id: uuid.UUID | None = None,
    ) -> int:
        """Count audit log records matching the supplied filters."""
        try:
            return self._audit_repo.count_logs(
                session,
                action=action,
                outcome=outcome,
                actor_type=actor_type,
                actor_user_id=actor_user_id,
                resource_type=resource_type,
                resource_id=resource_id,
                institution_id=institution_id,
                study_program_id=study_program_id,
            )
        except ValueError as exc:
            raise AuditLoggingError(str(exc), error_code="INVALID_AUDIT_FILTER") from exc
