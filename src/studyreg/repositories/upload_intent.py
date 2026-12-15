"""Repository for durable pre-registration UploadIntent records and conditional lease SQL."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import UploadIntent, UploadIntentStatus
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)

_SENTINEL = object()


class UploadIntentRepository:
    """Persistence and atomic conditional updates for `studyreg.upload_intents`."""

    def create(self, session: Session, intent: UploadIntent) -> UploadIntent:
        """Persist a new UploadIntent inside the caller's transaction (`flush()` only)."""
        try:
            session.add(intent)
            session.flush()
            session.refresh(intent)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="UploadIntent creation")
        return intent

    def get_by_id(
        self,
        session: Session,
        upload_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> UploadIntent | None:
        """Fetch an UploadIntent by primary key (`id`), optionally locking the row."""
        stmt = select(UploadIntent).where(UploadIntent.id == upload_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        upload_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> UploadIntent:
        """Fetch an UploadIntent by ID or raise RecordNotFoundError."""
        intent = self.get_by_id(session, upload_id, for_update=for_update)
        if intent is None:
            raise RecordNotFoundError(
                f"UploadIntent {upload_id} was not found.",
                error_code="UPLOAD_INTENT_NOT_FOUND",
            )
        return intent

    def get_by_source_document_id(
        self,
        session: Session,
        source_document_id: uuid.UUID,
    ) -> UploadIntent | None:
        """Fetch an UploadIntent by its reserved `source_document_id`, or None."""
        stmt = select(UploadIntent).where(UploadIntent.source_document_id == source_document_id)
        return session.scalar(stmt)

    def get_by_target_storage_key(
        self,
        session: Session,
        target_storage_key: str,
    ) -> UploadIntent | None:
        """Fetch an UploadIntent by its `target_storage_key`, or None."""
        stmt = select(UploadIntent).where(UploadIntent.target_storage_key == target_storage_key)
        return session.scalar(stmt)

    def list_expired_leases(
        self,
        session: Session,
        *,
        statuses: Sequence[str] = (
            UploadIntentStatus.PROMOTING.value,
            UploadIntentStatus.CLEANUP_PENDING.value,
        ),
        limit: int = 100,
    ) -> list[UploadIntent]:
        """Return leased UploadIntents whose lease has expired relative to PostgreSQL `now()`."""
        stmt = (
            select(UploadIntent)
            .where(
                UploadIntent.status.in_(tuple(statuses)),
                UploadIntent.lease_expires_at.is_not(None),
                UploadIntent.lease_expires_at <= func.now(),
            )
            .order_by(UploadIntent.lease_expires_at.asc(), UploadIntent.id.asc())
            .limit(limit)
        )
        return list(session.scalars(stmt).all())

    def conditional_transition(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        allowed_from_statuses: Sequence[str],
        new_status: str,
        new_worker_id: str | None | object = _SENTINEL,
        new_lease_expires_at: datetime | None | object = _SENTINEL,
        expected_worker_id: str | None = None,
        require_unexpired_lease: bool = False,
        require_expired_lease: bool = False,
    ) -> UploadIntent | None:
        """Atomically update an UploadIntent only when state and lease predicates hold."""
        predicates = [
            UploadIntent.id == upload_id,
            UploadIntent.status.in_(tuple(allowed_from_statuses)),
        ]
        if expected_worker_id is not None:
            predicates.append(UploadIntent.worker_id == expected_worker_id)
        if require_unexpired_lease:
            predicates.append(UploadIntent.lease_expires_at.is_not(None))
            predicates.append(UploadIntent.lease_expires_at > func.now())
        if require_expired_lease:
            predicates.append(UploadIntent.lease_expires_at.is_not(None))
            predicates.append(UploadIntent.lease_expires_at <= func.now())

        values: dict[str, object] = {
            "status": new_status,
            "updated_at": func.now(),
        }
        if new_worker_id is not _SENTINEL:
            values["worker_id"] = new_worker_id
        if new_lease_expires_at is not _SENTINEL:
            values["lease_expires_at"] = new_lease_expires_at

        stmt = update(UploadIntent).where(*predicates).values(**values)
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="UploadIntent update")

        if result.rowcount != 1:
            return None

        updated = self.get_by_id(session, upload_id, populate_existing=True)
        assert updated is not None
        return updated
