"""Append-only repository for IngestionEvent audit records.

Application code enforces append-only semantics by providing creation and
read methods only (no update or delete methods).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import IngestionEvent
from studyreg.repositories.exceptions import raise_translated_integrity_error


class IngestionEventRepository:
    """Append-only persistence and read queries for `studyreg.ingestion_events`."""

    def append(self, session: Session, event: IngestionEvent) -> IngestionEvent:
        """Append a single IngestionEvent inside the caller's transaction (`flush()` only)."""
        try:
            session.add(event)
            session.flush()
            session.refresh(event)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionEvent append")
        return event

    def get_by_id(
        self,
        session: Session,
        event_id: uuid.UUID,
    ) -> IngestionEvent | None:
        """Return an IngestionEvent by primary key, or None if missing."""
        stmt = select(IngestionEvent).where(IngestionEvent.id == event_id)
        return session.scalar(stmt)

    def list_for_job(
        self,
        session: Session,
        ingestion_job_id: uuid.UUID,
    ) -> list[IngestionEvent]:
        """List all events recorded for `ingestion_job_id` in chronological order."""
        stmt = (
            select(IngestionEvent)
            .where(IngestionEvent.ingestion_job_id == ingestion_job_id)
            .order_by(IngestionEvent.created_at.asc(), IngestionEvent.id.asc())
        )
        return list(session.scalars(stmt).all())
