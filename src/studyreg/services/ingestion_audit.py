"""Append-only IngestionEvent audit service with mandatory sanitization."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from studyreg.models import IngestionEvent, IngestionEventStatus, IngestionEventType
from studyreg.repositories import (
    ConstraintViolationError,
    ForeignKeyViolationError,
    IngestionEventRepository,
    RepositoryError,
)
from studyreg.security import scrub_pii
from studyreg.services.exceptions import EntityNotFoundError, RegistrationIntegrityError


def _scrub_metadata_values(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _scrub_metadata_values(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_metadata_values(item) for item in obj]
    if isinstance(obj, str):
        return scrub_pii(obj)
    return obj


class IngestionEventAuditService:
    """Append-only audit logging service for ingestion pipeline events.

    Note: Append-only behavior (no update/delete operations) is enforced at the
    repository and service boundary by application code, not by a PostgreSQL trigger.
    """

    def __init__(self, event_repo: IngestionEventRepository | None = None) -> None:
        self._event_repo = event_repo or IngestionEventRepository()

    def record_event(
        self,
        session: Session,
        *,
        ingestion_job_id: uuid.UUID,
        event_type: IngestionEventType | str,
        event_status: IngestionEventStatus | str,
        message: str | None = None,
        event_metadata: dict[str, Any] | None = None,
    ) -> IngestionEvent:
        """Append a sanitized audit event inside the caller's transaction."""
        scrubbed_message = scrub_pii(message) if message is not None else None
        scrubbed_metadata = (
            _scrub_metadata_values(event_metadata) if event_metadata is not None else None
        )
        try:
            event = IngestionEvent(
                ingestion_job_id=ingestion_job_id,
                event_type=IngestionEventType(event_type),
                event_status=IngestionEventStatus(event_status),
                message=scrubbed_message,
                event_metadata=scrubbed_metadata,
            )
        except ValueError as exc:
            raise RegistrationIntegrityError(
                f"Invalid ingestion event attributes: {exc}",
                error_code="INVALID_INGESTION_EVENT",
            ) from exc

        try:
            return self._event_repo.append(session, event)
        except ForeignKeyViolationError as exc:
            raise EntityNotFoundError(
                f"IngestionJob {ingestion_job_id} does not exist for audit event.",
                error_code="INGESTION_JOB_NOT_FOUND",
            ) from exc
        except (ConstraintViolationError, RepositoryError) as exc:
            raise RegistrationIntegrityError(
                str(exc),
                error_code=exc.error_code,
            ) from exc

    def list_job_events(
        self,
        session: Session,
        ingestion_job_id: uuid.UUID,
    ) -> list[IngestionEvent]:
        """Return chronological audit events recorded for `ingestion_job_id`."""
        return self._event_repo.list_for_job(session, ingestion_job_id)
