"""Safe retry allocation and Flow C preview-repair scheduling under parent doc locks."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.orm import Session

from studyreg.models import (
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    ProcessingStatus,
)
from studyreg.models.validators import sanitize_error_message
from studyreg.repositories.exceptions import DuplicateRecordError, RecordNotFoundError
from studyreg.repositories.ingestion_job import IngestionJobRepository
from studyreg.repositories.source_document import SourceDocumentRepository
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.worker.exceptions import (
    InvalidJobDocumentStateError,
    MaxRetryAttemptsReachedError,
    RetryNotEligibleError,
    is_retryable_error_code,
)
from studyreg.worker.preconditions import validate_job_document_preconditions

logger = logging.getLogger("studyreg.worker.retry")


class RetryAllocationService:
    """Allocates new IngestionJob attempts safely without mutating failed job history."""

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        job_repo: IngestionJobRepository | None = None,
        doc_repo: SourceDocumentRepository | None = None,
        audit_service: IngestionEventAuditService | None = None,
    ) -> None:
        if isinstance(max_attempts, bool) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer.")
        self._max_attempts = max_attempts
        self._job_repo = job_repo or IngestionJobRepository()
        self._doc_repo = doc_repo or SourceDocumentRepository()
        self._audit_service = audit_service or IngestionEventAuditService()

    def allocate_retry(
        self,
        session: Session,
        *,
        failed_job_id: uuid.UUID,
        max_attempts: int | None = None,
        reason: str | None = None,
    ) -> IngestionJob:
        """Create a new `'pending'` `attempt_number + 1` job preserving `job_type`."""
        attempt_ceiling = self._max_attempts if max_attempts is None else max_attempts
        if isinstance(attempt_ceiling, bool) or attempt_ceiling < 1:
            raise ValueError("max_attempts must be a positive integer.")

        snapshot = self._job_repo.get_by_id_or_raise(session, failed_job_id)
        # Strict lock ordering: SourceDocument BEFORE IngestionJob.
        doc = self._doc_repo.get_by_id_or_raise(
            session,
            snapshot.source_document_id,
            for_update=True,
        )
        failed_job = self._job_repo.get_by_id(
            session,
            failed_job_id,
            for_update=True,
            populate_existing=True,
        )
        if failed_job is None:
            raise RecordNotFoundError(
                f"IngestionJob {failed_job_id} was not found.",
                error_code="INGESTION_JOB_NOT_FOUND",
            )

        if failed_job.status != IngestionJobStatus.FAILED.value:
            raise RetryNotEligibleError(
                f"Only failed ingestion jobs can be retried (got {failed_job.status!r}).",
                error_code="JOB_NOT_FAILED",
            )

        if not is_retryable_error_code(failed_job.error_code):
            raise RetryNotEligibleError(
                f"Ingestion failure {failed_job.error_code!r} is marked permanent/non-retryable.",
                error_code="NON_RETRYABLE_ERROR",
            )

        existing_jobs = self._job_repo.list_for_document(session, doc.id)
        for existing in existing_jobs:
            if existing.status in (
                IngestionJobStatus.PENDING.value,
                IngestionJobStatus.PROCESSING.value,
            ):
                raise RetryNotEligibleError(
                    "SourceDocument already has an active pending or processing ingestion job.",
                    error_code="ACTIVE_JOB_ALREADY_EXISTS",
                )

        highest_attempt = max(job.attempt_number for job in existing_jobs)
        if failed_job.attempt_number < highest_attempt:
            raise RetryNotEligibleError(
                "Only the latest failed attempt may be retried.",
                error_code="SUPERSEDED_FAILED_ATTEMPT",
            )

        if failed_job.attempt_number >= attempt_ceiling or highest_attempt >= attempt_ceiling:
            raise MaxRetryAttemptsReachedError(
                f"Maximum ingestion attempts ({attempt_ceiling}) reached for document.",
                error_code="MAX_RETRY_ATTEMPTS_REACHED",
            )

        job_type = validate_job_document_preconditions(
            failed_job.job_type,
            doc,
            phase="retry",
        )

        new_attempt = failed_job.attempt_number + 1
        new_job = IngestionJob(
            source_document_id=doc.id,
            attempt_number=new_attempt,
            job_type=job_type.value,
            status=IngestionJobStatus.PENDING.value,
        )
        try:
            created = self._job_repo.create(session, new_job)
        except DuplicateRecordError as exc:
            raise RetryNotEligibleError(
                "SourceDocument already has an active pending or processing ingestion job.",
                error_code="ACTIVE_JOB_ALREADY_EXISTS",
            ) from exc

        safe_reason = (
            sanitize_error_message(reason, max_length=200)
            if reason is not None
            else f"Scheduled retry attempt {new_attempt} after failure ({failed_job.error_code})."
        )
        self._audit_service.record_event(
            session,
            ingestion_job_id=created.id,
            event_type=IngestionEventType.RECONCILIATION,
            event_status=IngestionEventStatus.STARTED,
            message=safe_reason,
            event_metadata={
                "phase": "retry_allocated",
                "prior_job_id": str(failed_job.id),
                "prior_attempt_number": failed_job.attempt_number,
                "prior_error_code": failed_job.error_code,
                "new_attempt_number": new_attempt,
                "job_type": job_type.value,
            },
        )
        logger.info(
            "Allocated ingestion retry job",
            extra={
                "job_id": str(created.id),
                "source_document_id": str(doc.id),
                "job_type": job_type.value,
                "attempt_number": new_attempt,
                "event": "retry_allocated",
            },
        )
        return created

    def schedule_preview_repair_job(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
        reason: str,
        mark_degraded: bool = True,
        if_not_active: bool = True,
    ) -> IngestionJob | None:
        """Inspect active jobs first; mark `'degraded'` & enqueue Flow C repair when safe."""
        doc = self._doc_repo.get_by_id_or_raise(
            session,
            source_document_id,
            for_update=True,
        )
        committed_values = (
            doc.active_ingestion_job_id,
            doc.last_committed_status,
            doc.active_preview_generation,
        )
        if not all(value is not None for value in committed_values):
            raise InvalidJobDocumentStateError(
                "preview_repair requires an existing committed document corpus.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        if doc.last_committed_status not in (
            ProcessingStatus.COMPLETED.value,
            ProcessingStatus.PARTIAL.value,
        ):
            raise InvalidJobDocumentStateError(
                "preview_repair requires last_committed_status to be 'completed' or 'partial'.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        if doc.processing_status not in (
            ProcessingStatus.DEGRADED.value,
            ProcessingStatus.COMPLETED.value,
            ProcessingStatus.PARTIAL.value,
        ):
            raise InvalidJobDocumentStateError(
                f"preview_repair cannot be scheduled for status {doc.processing_status!r}.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )

        existing_jobs = self._job_repo.list_for_document(session, doc.id)
        active_jobs = [
            job
            for job in existing_jobs
            if job.status
            in (
                IngestionJobStatus.PENDING.value,
                IngestionJobStatus.PROCESSING.value,
            )
        ]
        for active in active_jobs:
            if active.job_type == IngestionJobType.REINGESTION.value:
                # Never downgrade or interfere with an active Flow B re-ingestion.
                if if_not_active:
                    return None
                raise RetryNotEligibleError(
                    "Active reingestion job prevents scheduling preview_repair.",
                    error_code="ACTIVE_JOB_ALREADY_EXISTS",
                )

        if active_jobs:
            if (
                any(j.job_type == IngestionJobType.PREVIEW_REPAIR.value for j in active_jobs)
                and mark_degraded
                and doc.processing_status != ProcessingStatus.DEGRADED.value
            ):
                self._doc_repo.update_processing_status(
                    session,
                    doc.id,
                    processing_status=ProcessingStatus.DEGRADED,
                )
            if if_not_active:
                return None
            raise RetryNotEligibleError(
                "SourceDocument already has an active pending or processing job.",
                error_code="ACTIVE_JOB_ALREADY_EXISTS",
            )

        if mark_degraded and doc.processing_status != ProcessingStatus.DEGRADED.value:
            updated_doc = self._doc_repo.update_processing_status(
                session,
                doc.id,
                processing_status=ProcessingStatus.DEGRADED,
            )
            assert updated_doc is not None
            doc = updated_doc

        validate_job_document_preconditions(
            IngestionJobType.PREVIEW_REPAIR,
            doc,
            phase="retry",
        )

        next_attempt = max((job.attempt_number for job in existing_jobs), default=0) + 1
        repair_job = IngestionJob(
            source_document_id=doc.id,
            attempt_number=next_attempt,
            job_type=IngestionJobType.PREVIEW_REPAIR.value,
            status=IngestionJobStatus.PENDING.value,
        )
        try:
            with session.begin_nested():
                created = self._job_repo.create(session, repair_job)
        except DuplicateRecordError as exc:
            if if_not_active:
                return None
            raise RetryNotEligibleError(
                "SourceDocument already has an active pending or processing job.",
                error_code="ACTIVE_JOB_ALREADY_EXISTS",
            ) from exc

        safe_reason = sanitize_error_message(reason, max_length=200) or "Preview repair scheduled."
        self._audit_service.record_event(
            session,
            ingestion_job_id=created.id,
            event_type=IngestionEventType.PREVIEW_REPAIR,
            event_status=IngestionEventStatus.STARTED,
            message=safe_reason,
            event_metadata={
                "phase": "preview_repair_scheduled",
                "job_type": IngestionJobType.PREVIEW_REPAIR.value,
                "attempt_number": next_attempt,
                "active_preview_generation": doc.active_preview_generation,
            },
        )
        return created
