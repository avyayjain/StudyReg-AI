"""Repository for IngestionJob persistence and atomic lease-backed SQL operations."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import IngestionJob, IngestionJobStatus
from studyreg.models.validators import sanitize_error_message, validate_optional_worker_id
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)


class IngestionJobRepository:
    """Parameterized persistence and worker-lease operations for `studyreg.ingestion_jobs`."""

    def create(self, session: Session, job: IngestionJob) -> IngestionJob:
        """Persist an IngestionJob inside the caller's transaction (`flush()` only)."""
        try:
            session.add(job)
            session.flush()
            session.refresh(job)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionJob creation")
        return job

    def get_by_id(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> IngestionJob | None:
        """Fetch an IngestionJob by primary key, optionally locking the row."""
        stmt = select(IngestionJob).where(IngestionJob.id == job_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> IngestionJob:
        """Fetch an IngestionJob by ID or raise RecordNotFoundError."""
        job = self.get_by_id(session, job_id, for_update=for_update)
        if job is None:
            raise RecordNotFoundError(
                f"IngestionJob {job_id} was not found.",
                error_code="INGESTION_JOB_NOT_FOUND",
            )
        return job

    def get_by_document_and_attempt(
        self,
        session: Session,
        source_document_id: uuid.UUID,
        attempt_number: int,
    ) -> IngestionJob | None:
        """Fetch an IngestionJob matching `(source_document_id, attempt_number)`."""
        stmt = select(IngestionJob).where(
            IngestionJob.source_document_id == source_document_id,
            IngestionJob.attempt_number == attempt_number,
        )
        return session.scalar(stmt)

    def list_for_document(
        self,
        session: Session,
        source_document_id: uuid.UUID,
    ) -> list[IngestionJob]:
        """Return all IngestionJob attempts for a document ordered by `attempt_number`."""
        stmt = (
            select(IngestionJob)
            .where(IngestionJob.source_document_id == source_document_id)
            .order_by(IngestionJob.attempt_number.asc())
        )
        return list(session.scalars(stmt).all())

    def list_expired_processing_leases(
        self,
        session: Session,
        *,
        limit: int = 100,
    ) -> list[IngestionJob]:
        """Return `'processing'` jobs whose lease has expired according to DB time."""
        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.status == IngestionJobStatus.PROCESSING.value,
                IngestionJob.lease_expires_at.is_not(None),
                IngestionJob.lease_expires_at <= func.now(),
            )
            .order_by(IngestionJob.lease_expires_at.asc(), IngestionJob.id.asc())
            .limit(limit)
        )
        return list(session.scalars(stmt).all())

    def claim_next_pending(
        self,
        session: Session,
        *,
        worker_id: str,
        lease_expires_at: datetime,
    ) -> IngestionJob | None:
        """Lock the oldest pending unleased job via `SKIP LOCKED` and claim it atomically."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to claim an IngestionJob.")

        candidate_id = session.scalar(
            select(IngestionJob.id)
            .where(
                IngestionJob.status == IngestionJobStatus.PENDING.value,
                IngestionJob.worker_id.is_(None),
                IngestionJob.lease_expires_at.is_(None),
            )
            .order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if candidate_id is None:
            return None

        return self.claim_by_id(
            session,
            candidate_id,
            worker_id=normalized_worker,
            lease_expires_at=lease_expires_at,
            reclaim_expired=False,
        )

    def claim_by_id(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        worker_id: str,
        lease_expires_at: datetime,
        reclaim_expired: bool = False,
    ) -> IngestionJob | None:
        """Atomically claim a pending job (or expired processing job if `reclaim_expired`)."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to claim an IngestionJob.")

        eligibility = (IngestionJob.status == IngestionJobStatus.PENDING.value) & (
            IngestionJob.worker_id.is_(None)
        )
        if reclaim_expired:
            eligibility = eligibility | (
                (IngestionJob.status == IngestionJobStatus.PROCESSING.value)
                & IngestionJob.lease_expires_at.is_not(None)
                & (IngestionJob.lease_expires_at <= func.now())
            )

        stmt = (
            update(IngestionJob)
            .where(IngestionJob.id == job_id, eligibility)
            .values(
                status=IngestionJobStatus.PROCESSING.value,
                started_at=func.coalesce(IngestionJob.started_at, func.now()),
                worker_id=normalized_worker,
                heartbeat_at=func.now(),
                lease_expires_at=lease_expires_at,
                updated_at=func.now(),
            )
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionJob claim")

        if result.rowcount != 1:
            return None

        claimed = self.get_by_id(session, job_id, populate_existing=True)
        assert claimed is not None
        return claimed

    def renew_lease(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        worker_id: str,
        new_lease_expires_at: datetime,
    ) -> IngestionJob | None:
        """Extend heartbeat and lease expiry only for the active owner with unexpired lease."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to renew an IngestionJob lease.")

        stmt = (
            update(IngestionJob)
            .where(
                IngestionJob.id == job_id,
                IngestionJob.status == IngestionJobStatus.PROCESSING.value,
                IngestionJob.worker_id == normalized_worker,
                IngestionJob.lease_expires_at.is_not(None),
                IngestionJob.lease_expires_at > func.now(),
            )
            .values(
                heartbeat_at=func.now(),
                lease_expires_at=new_lease_expires_at,
                updated_at=func.now(),
            )
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionJob lease renewal")

        if result.rowcount != 1:
            return None

        renewed = self.get_by_id(session, job_id, populate_existing=True)
        assert renewed is not None
        return renewed

    def transition_terminal(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        target_status: IngestionJobStatus,
        worker_id: str | None = None,
        require_active_lease: bool = True,
        allow_expired_reclaim: bool = False,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> IngestionJob | None:
        """Transition a `'processing'` job to terminal `'completed'` or `'failed'` and release."""
        if target_status not in {IngestionJobStatus.COMPLETED, IngestionJobStatus.FAILED}:
            raise ValueError("target_status must be 'completed' or 'failed'.")

        predicates = [
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.PROCESSING.value,
        ]
        if allow_expired_reclaim:
            predicates.append(IngestionJob.lease_expires_at.is_not(None))
            predicates.append(IngestionJob.lease_expires_at <= func.now())
        elif require_active_lease:
            normalized_worker = validate_optional_worker_id(worker_id)
            if normalized_worker is None:
                raise ValueError("worker_id is required for active-lease terminal transition.")
            predicates.append(IngestionJob.worker_id == normalized_worker)
            predicates.append(IngestionJob.lease_expires_at.is_not(None))
            predicates.append(IngestionJob.lease_expires_at > func.now())

        sanitized_msg = (
            sanitize_error_message(error_message, max_length=500)
            if target_status == IngestionJobStatus.FAILED
            else None
        )
        cleaned_code = (
            error_code.strip()[:64]
            if (target_status == IngestionJobStatus.FAILED and error_code)
            else None
        )

        stmt = (
            update(IngestionJob)
            .where(*predicates)
            .values(
                status=target_status.value,
                completed_at=func.greatest(
                    func.now(),
                    func.coalesce(IngestionJob.started_at, func.now()),
                ),
                error_code=cleaned_code,
                sanitized_error_message=sanitized_msg,
                worker_id=None,
                lease_expires_at=None,
                updated_at=func.now(),
            )
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionJob terminal transition")

        if result.rowcount != 1:
            return None

        finished = self.get_by_id(session, job_id, populate_existing=True)
        assert finished is not None
        return finished
