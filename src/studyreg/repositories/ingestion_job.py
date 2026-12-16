"""Repository for IngestionJob persistence and atomic lease-backed SQL operations."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import IngestionJob, IngestionJobStatus
from studyreg.models.validators import sanitize_error_message, validate_optional_worker_id
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)

MAX_CANDIDATE_BATCH_SIZE = 1000
MAX_LEASE_DURATION_SECONDS = 86400


def _resolve_lease_expiry_value(
    *,
    lease_expires_at: datetime | None,
    lease_duration_seconds: int | None,
) -> object:
    if (lease_expires_at is None) == (lease_duration_seconds is None):
        raise ValueError("Provide exactly one of lease_expires_at or lease_duration_seconds.")
    if lease_duration_seconds is not None:
        if (
            isinstance(lease_duration_seconds, bool)
            or not isinstance(lease_duration_seconds, int)
            or lease_duration_seconds <= 0
            or lease_duration_seconds > MAX_LEASE_DURATION_SECONDS
        ):
            raise ValueError(
                f"lease_duration_seconds must be an integer in [1, {MAX_LEASE_DURATION_SECONDS}]."
            )
        return func.now() + timedelta(seconds=lease_duration_seconds)
    return lease_expires_at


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

    def list_pending_candidate_batch(
        self,
        session: Session,
        after_created_at: datetime | None = None,
        after_id: uuid.UUID | None = None,
        limit: int = 10,
    ) -> list[IngestionJob]:
        """Read-only keyset-paginated batch of unleased `'pending'` jobs without locking.

        Ordered deterministically by `(created_at ASC, id ASC)`. Caller manages cursor state:
        to prevent head-of-line starvation when contended jobs exceed a bounded poll scan,
        workers preserve `(after_created_at, after_id)` across poll cycles until reaching
        end-of-queue (`len(batch) < limit` or empty result), then wrap back to `(None, None)`.
        """
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_CANDIDATE_BATCH_SIZE)
        ):
            raise ValueError(f"limit must be an integer in [1, {MAX_CANDIDATE_BATCH_SIZE}].")
        if (after_created_at is None) != (after_id is None):
            raise ValueError("after_created_at and after_id must both be provided or both be None.")

        stmt = select(IngestionJob).where(
            IngestionJob.status == IngestionJobStatus.PENDING.value,
            IngestionJob.worker_id.is_(None),
            IngestionJob.lease_expires_at.is_(None),
        )
        if after_created_at is not None and after_id is not None:
            if (
                not isinstance(after_created_at, datetime)
                or after_created_at.tzinfo is None
                or after_created_at.utcoffset() is None
            ):
                raise ValueError("after_created_at must be a timezone-aware datetime.")
            if not isinstance(after_id, uuid.UUID):
                raise ValueError("after_id must be a UUID.")
            stmt = stmt.where(
                tuple_(IngestionJob.created_at, IngestionJob.id) > (after_created_at, after_id)
            )

        stmt = stmt.order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc()).limit(limit)
        return list(session.scalars(stmt).all())

    def claim_next_pending(
        self,
        session: Session,
        *,
        worker_id: str,
        lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
    ) -> IngestionJob | None:
        """Lock the oldest pending unleased job via `SKIP LOCKED` and claim it atomically."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to claim an IngestionJob.")
        _resolve_lease_expiry_value(
            lease_expires_at=lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )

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
            lease_duration_seconds=lease_duration_seconds,
            reclaim_expired=False,
        )

    def claim_by_id(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        worker_id: str,
        lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
        reclaim_expired: bool = False,
    ) -> IngestionJob | None:
        """Atomically claim a pending job (or expired processing job if `reclaim_expired`)."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to claim an IngestionJob.")
        expiry_value = _resolve_lease_expiry_value(
            lease_expires_at=lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )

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
                lease_expires_at=expiry_value,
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
        new_lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
    ) -> IngestionJob | None:
        """Extend heartbeat and lease expiry only for the active owner with unexpired lease."""
        normalized_worker = validate_optional_worker_id(worker_id)
        if normalized_worker is None:
            raise ValueError("worker_id is required to renew an IngestionJob lease.")
        expiry_value = _resolve_lease_expiry_value(
            lease_expires_at=new_lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )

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
                lease_expires_at=expiry_value,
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

    def fail_pending_invalid_job(
        self,
        session: Session,
        job_id: uuid.UUID,
        *,
        error_code: str = "INVALID_JOB_DOCUMENT_STATE",
        error_message: str | None = None,
    ) -> IngestionJob | None:
        """Conditionally mark an unleased `'pending'` job terminally `'failed'`."""
        sanitized_msg = sanitize_error_message(error_message, max_length=500)
        cleaned_code = error_code.strip()[:64] if error_code else "INVALID_JOB_DOCUMENT_STATE"
        stmt = (
            update(IngestionJob)
            .where(
                IngestionJob.id == job_id,
                IngestionJob.status == IngestionJobStatus.PENDING.value,
                IngestionJob.worker_id.is_(None),
                IngestionJob.lease_expires_at.is_(None),
            )
            .values(
                status=IngestionJobStatus.FAILED.value,
                completed_at=func.now(),
                error_code=cleaned_code,
                sanitized_error_message=sanitized_msg,
                updated_at=func.now(),
            )
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="IngestionJob invalid-state failure")

        if result.rowcount != 1:
            return None

        finished = self.get_by_id(session, job_id, populate_existing=True)
        assert finished is not None
        return finished
