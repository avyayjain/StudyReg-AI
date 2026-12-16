"""Database-backed worker lease operations for IngestionJob records."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from studyreg.models import IngestionJob, IngestionJobStatus
from studyreg.repositories import IngestionJobRepository
from studyreg.repositories.ingestion_job import MAX_LEASE_DURATION_SECONDS
from studyreg.services.exceptions import (
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
)
from studyreg.services.upload_intent_service import _require_aware_lease, _require_worker_id


def validate_lease_duration_seconds(lease_duration_seconds: int) -> int:
    """Validate lease duration bounds in seconds without relying on host clocks."""
    if (
        isinstance(lease_duration_seconds, bool)
        or not isinstance(lease_duration_seconds, int)
        or lease_duration_seconds <= 0
        or lease_duration_seconds > MAX_LEASE_DURATION_SECONDS
    ):
        raise LeaseOwnershipError(
            "lease_duration_seconds must be an integer between 1 and "
            f"{MAX_LEASE_DURATION_SECONDS}.",
            error_code="INVALID_LEASE_DURATION",
        )
    return lease_duration_seconds


class IngestionJobLeaseService:
    """Atomic database lease claim, renewal, expiry inspection, and release for IngestionJob."""

    def __init__(self, job_repo: IngestionJobRepository | None = None) -> None:
        self._job_repo = job_repo or IngestionJobRepository()

    def calculate_lease_expiry(
        self,
        session: Session,
        *,
        lease_duration_seconds: int,
    ) -> datetime:
        """Compute lease expiry timestamp directly from PostgreSQL server `func.now()`."""
        seconds = validate_lease_duration_seconds(lease_duration_seconds)
        expiry = session.scalar(select(func.now() + timedelta(seconds=seconds)))
        assert expiry is not None
        return expiry

    def _validate_expiry_inputs(
        self,
        session: Session,
        *,
        lease_expires_at: datetime | None,
        lease_duration_seconds: int | None,
    ) -> tuple[datetime | None, int | None]:
        if (lease_expires_at is None) == (lease_duration_seconds is None):
            raise LeaseOwnershipError(
                "Provide exactly one of lease_expires_at or lease_duration_seconds.",
                error_code="INVALID_LEASE_DURATION",
            )
        if lease_duration_seconds is not None:
            return None, validate_lease_duration_seconds(lease_duration_seconds)
        assert lease_expires_at is not None
        return _require_aware_lease(session, lease_expires_at, require_future=True), None

    def claim_next_pending_job(
        self,
        session: Session,
        *,
        worker_id: str,
        lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
    ) -> IngestionJob | None:
        """Claim the oldest unleased `'pending'` job cleanly via `SKIP LOCKED`."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease, validated_seconds = self._validate_expiry_inputs(
            session,
            lease_expires_at=lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )
        return self._job_repo.claim_next_pending(
            session,
            worker_id=normalized_worker,
            lease_expires_at=validated_lease,
            lease_duration_seconds=validated_seconds,
        )

    def claim_job(
        self,
        session: Session,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
        reclaim_expired: bool = False,
    ) -> IngestionJob:
        """Claim a specific `'pending'` job (or expired `'processing'` job if permitted)."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease, validated_seconds = self._validate_expiry_inputs(
            session,
            lease_expires_at=lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )
        claimed = self._job_repo.claim_by_id(
            session,
            job_id,
            worker_id=normalized_worker,
            lease_expires_at=validated_lease,
            lease_duration_seconds=validated_seconds,
            reclaim_expired=reclaim_expired,
        )
        if claimed is not None:
            return claimed

        current = self._job_repo.get_by_id(session, job_id, populate_existing=True)
        if current is None:
            raise EntityNotFoundError(
                f"IngestionJob {job_id} was not found.",
                error_code="INGESTION_JOB_NOT_FOUND",
            )
        if current.status in {
            IngestionJobStatus.COMPLETED.value,
            IngestionJobStatus.FAILED.value,
        }:
            raise InvalidStateTransitionError(
                f"Cannot claim terminal IngestionJob {job_id} in status {current.status!r}."
            )
        raise LeaseOwnershipError(
            f"IngestionJob {job_id} is already actively leased by another worker.",
            error_code="JOB_ALREADY_LEASED",
        )

    def renew_job_lease(
        self,
        session: Session,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        new_lease_expires_at: datetime | None = None,
        lease_duration_seconds: int | None = None,
    ) -> IngestionJob:
        """Extend heartbeat & lease only if `worker_id` still holds an unexpired lease."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease, validated_seconds = self._validate_expiry_inputs(
            session,
            lease_expires_at=new_lease_expires_at,
            lease_duration_seconds=lease_duration_seconds,
        )
        renewed = self._job_repo.renew_lease(
            session,
            job_id,
            worker_id=normalized_worker,
            new_lease_expires_at=validated_lease,
            lease_duration_seconds=validated_seconds,
        )
        if renewed is not None:
            return renewed

        current = self._job_repo.get_by_id(session, job_id, populate_existing=True)
        if current is None:
            raise EntityNotFoundError(
                f"IngestionJob {job_id} was not found.",
                error_code="INGESTION_JOB_NOT_FOUND",
            )
        if current.status != IngestionJobStatus.PROCESSING.value:
            raise InvalidStateTransitionError(
                f"Cannot renew lease for IngestionJob {job_id} in status {current.status!r}."
            )
        if current.worker_id != normalized_worker:
            raise LeaseOwnershipError(
                f"Worker {normalized_worker!r} does not own IngestionJob {job_id}.",
                error_code="LOST_LEASE_OWNERSHIP",
            )
        raise LeaseOwnershipError(
            f"IngestionJob {job_id} lease has expired and cannot be renewed.",
            error_code="LEASE_EXPIRED",
        )

    def complete_job(
        self,
        session: Session,
        *,
        job_id: uuid.UUID,
        worker_id: str,
    ) -> IngestionJob:
        """Mark a leased `'processing'` job `'completed'` and clear worker/lease ownership."""
        normalized_worker = _require_worker_id(worker_id)
        finished = self._job_repo.transition_terminal(
            session,
            job_id,
            target_status=IngestionJobStatus.COMPLETED,
            worker_id=normalized_worker,
            require_active_lease=True,
        )
        if finished is not None:
            return finished
        raise self._diagnose_terminal_failure(session, job_id=job_id, worker_id=normalized_worker)

    def fail_job(
        self,
        session: Session,
        *,
        job_id: uuid.UUID,
        worker_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        reclaim_expired: bool = False,
    ) -> IngestionJob:
        """Mark a `'processing'` job `'failed'` (owner lease or expired-lease takeover)."""
        if not reclaim_expired and worker_id is None:
            raise LeaseOwnershipError(
                "worker_id is required unless reclaim_expired=True.",
                error_code="INVALID_WORKER_ID",
            )
        normalized_worker = _require_worker_id(worker_id) if worker_id is not None else None
        finished = self._job_repo.transition_terminal(
            session,
            job_id,
            target_status=IngestionJobStatus.FAILED,
            worker_id=normalized_worker,
            require_active_lease=not reclaim_expired,
            allow_expired_reclaim=reclaim_expired,
            error_code=error_code,
            error_message=error_message,
        )
        if finished is not None:
            return finished
        raise self._diagnose_terminal_failure(
            session,
            job_id=job_id,
            worker_id=normalized_worker,
            reclaim_expired=reclaim_expired,
        )

    def _diagnose_terminal_failure(
        self,
        session: Session,
        *,
        job_id: uuid.UUID,
        worker_id: str | None,
        reclaim_expired: bool = False,
    ) -> EntityNotFoundError | InvalidStateTransitionError | LeaseOwnershipError:
        current = self._job_repo.get_by_id(session, job_id, populate_existing=True)
        if current is None:
            return EntityNotFoundError(
                f"IngestionJob {job_id} was not found.",
                error_code="INGESTION_JOB_NOT_FOUND",
            )
        if current.status != IngestionJobStatus.PROCESSING.value:
            return InvalidStateTransitionError(
                f"IngestionJob {job_id} cannot finish from status {current.status!r}."
            )
        now = session.scalar(select(func.now()))
        assert now is not None
        if reclaim_expired and (current.lease_expires_at is None or current.lease_expires_at > now):
            return LeaseOwnershipError(
                f"IngestionJob {job_id} still has an active unexpired lease.",
                error_code="LEASE_STILL_ACTIVE",
            )
        if worker_id is not None and current.worker_id != worker_id:
            return LeaseOwnershipError(
                f"Worker {worker_id!r} does not own IngestionJob {job_id}.",
                error_code="LOST_LEASE_OWNERSHIP",
            )
        return LeaseOwnershipError(
            f"IngestionJob {job_id} lease has expired.",
            error_code="LEASE_EXPIRED",
        )

    def list_expired_jobs(self, session: Session, *, limit: int = 100) -> list[IngestionJob]:
        """Return `'processing'` jobs whose lease has expired per PostgreSQL `now()`."""
        return self._job_repo.list_expired_processing_leases(session, limit=limit)
