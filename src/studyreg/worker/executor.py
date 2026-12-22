"""Lease-fenced single-job executor implementing Flows A, B, and C cleanly."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from studyreg.db.session import db_session
from studyreg.models import (
    Chunk,
    ChunkElement,
    ChunkEmbedding,
    DocumentPage,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJobStatus,
    IngestionJobType,
    Paragraph,
    ProcessingStatus,
    RegulationVersion,
    Section,
    Table,
)
from studyreg.models.validators import sanitize_error_message
from studyreg.repositories.derived_content import DerivedContentRepository
from studyreg.repositories.ingestion_job import IngestionJobRepository
from studyreg.repositories.source_document import SourceDocumentRepository
from studyreg.services.exceptions import (
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    ServiceError,
)
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.services.program_admin import ProgramAdminService
from studyreg.storage.exceptions import StorageError
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.locking import SentinelFileLock
from studyreg.storage.preview_generations import preview_generation_page_relative_key
from studyreg.worker.context import JobExecutionContext
from studyreg.worker.exceptions import (
    AmbiguousCommitOutcomeError,
    InvalidJobDocumentStateError,
    ProcessorExecutionError,
    WorkerError,
)
from studyreg.worker.heartbeat import LeaseHeartbeatController
from studyreg.worker.preconditions import validate_job_document_preconditions
from studyreg.worker.processor import DocumentProcessor, ProcessorExecutionResult

logger = logging.getLogger("studyreg.worker.executor")

JobOutcomeStatus = Literal["completed", "failed", "skipped_conflict", "ownership_lost"]


@dataclass(frozen=True, slots=True)
class JobExecutionOutcome:
    """Typed summary of one job execution attempt."""

    status: JobOutcomeStatus
    job_id: uuid.UUID
    source_document_id: uuid.UUID | None
    job_type: IngestionJobType | None
    attempt_number: int | None
    error_code: str | None = None
    error_message: str | None = None


class SingleJobExecutor:
    """Executes one IngestionJob end-to-end across Tx B, processor run, Tx C / Tx F."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        storage: LocalDocumentStorage,
        processor: DocumentProcessor,
        lease_duration_seconds: int,
        heartbeat_interval_seconds: float,
        enable_heartbeat: bool = True,
        job_repo: IngestionJobRepository | None = None,
        doc_repo: SourceDocumentRepository | None = None,
        lease_service: IngestionJobLeaseService | None = None,
        audit_service: IngestionEventAuditService | None = None,
        derived_content_repo: DerivedContentRepository | None = None,
        fingerprint_service: ProgramAdminService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._processor = processor
        self._lease_duration_seconds = lease_duration_seconds
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._enable_heartbeat = enable_heartbeat
        self._job_repo = job_repo or IngestionJobRepository()
        self._doc_repo = doc_repo or SourceDocumentRepository()
        self._lease_service = lease_service or IngestionJobLeaseService(job_repo=self._job_repo)
        self._audit_service = audit_service or IngestionEventAuditService()
        self._derived_content_repo = derived_content_repo or DerivedContentRepository()
        self._fingerprint_service = fingerprint_service or ProgramAdminService()

    def execute_job(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        job_lock: SentinelFileLock,
        reclaim_expired: bool = False,
    ) -> JobExecutionOutcome:
        """Execute `job_id` while caller holds `job_lock` cleanly outside transactions."""
        claim = self._run_transaction_b(
            job_id=job_id,
            worker_id=worker_id,
            job_lock=job_lock,
            reclaim_expired=reclaim_expired,
        )
        if isinstance(claim, JobExecutionOutcome):
            return claim

        context = claim
        heartbeat: LeaseHeartbeatController | None = None
        if self._enable_heartbeat:
            heartbeat = LeaseHeartbeatController(
                session_factory=self._session_factory,
                lease_service=self._lease_service,
                context=context,
                heartbeat_interval_seconds=self._heartbeat_interval_seconds,
                lease_duration_seconds=self._lease_duration_seconds,
            )
            heartbeat.start()

        try:
            self._storage.create_job_scratch(context.job_id, job_lock=job_lock)
            self._verify_permanent_source_pdf(context)
            context.check_active_or_raise()

            result = self._processor.process(context, storage=self._storage)
            if heartbeat is not None:
                heartbeat.stop()

            context.check_active_or_raise()
            self._verify_generation_pre_commit(context, result)

            self._run_transaction_c(context, result)
            self._safe_cleanup_scratch(context.job_id, job_lock=job_lock)

            logger.info(
                "Ingestion job completed",
                extra={
                    "job_id": str(context.job_id),
                    "source_document_id": str(context.source_document_id),
                    "job_type": context.job_type.value,
                    "worker_id": context.worker_id,
                    "attempt_number": context.attempt_number,
                    "event": "job_completed",
                },
            )
            return JobExecutionOutcome(
                status="completed",
                job_id=context.job_id,
                source_document_id=context.source_document_id,
                job_type=context.job_type,
                attempt_number=context.attempt_number,
            )

        except LeaseOwnershipError as exc:
            if heartbeat is not None:
                heartbeat.stop()
            self._safe_cleanup_scratch(context.job_id, job_lock=job_lock)
            logger.warning(
                "Aborting job after lease ownership loss",
                extra={
                    "job_id": str(context.job_id),
                    "source_document_id": str(context.source_document_id),
                    "job_type": context.job_type.value,
                    "worker_id": context.worker_id,
                    "attempt_number": context.attempt_number,
                    "error_code": exc.error_code,
                },
            )
            return JobExecutionOutcome(
                status="ownership_lost",
                job_id=context.job_id,
                source_document_id=context.source_document_id,
                job_type=context.job_type,
                attempt_number=context.attempt_number,
                error_code=exc.error_code,
                error_message=str(exc),
            )

        except AmbiguousCommitOutcomeError:
            if heartbeat is not None:
                heartbeat.stop()
            logger.error(
                "Transaction C commit outcome ambiguous; preserving job and generation",
                extra={
                    "job_id": str(context.job_id),
                    "source_document_id": str(context.source_document_id),
                    "job_type": context.job_type.value,
                    "worker_id": context.worker_id,
                    "attempt_number": context.attempt_number,
                    "error_code": "AMBIGUOUS_COMMIT_OUTCOME",
                },
            )
            raise

        except (ProcessorExecutionError, StorageError, WorkerError, ServiceError) as exc:
            if heartbeat is not None:
                heartbeat.stop()
            return self._handle_failure_after_claim(context, exc, job_lock=job_lock)

        except SQLAlchemyError:
            if heartbeat is not None:
                heartbeat.stop()
            return self._handle_failure_after_claim(
                context,
                ProcessorExecutionError(
                    "Database error during ingestion job execution.",
                    error_code="TRANSIENT_DB_ERROR",
                    retryable=True,
                ),
                job_lock=job_lock,
            )

        except Exception:
            if heartbeat is not None:
                heartbeat.stop()
            logger.exception(
                "Unexpected worker failure during document processing",
                extra={"job_id": str(context.job_id)},
            )
            return self._handle_failure_after_claim(
                context,
                ProcessorExecutionError(
                    "Unexpected worker failure during document processing.",
                    error_code="PROCESSOR_EXECUTION_ERROR",
                    retryable=True,
                ),
                job_lock=job_lock,
            )

    def _run_transaction_b(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        job_lock: SentinelFileLock,
        reclaim_expired: bool,
    ) -> JobExecutionContext | JobExecutionOutcome:
        try:
            with db_session(self._session_factory) as session:
                job_snapshot = self._job_repo.get_by_id(session, job_id)
                if job_snapshot is None:
                    return JobExecutionOutcome(
                        status="skipped_conflict",
                        job_id=job_id,
                        source_document_id=None,
                        job_type=None,
                        attempt_number=None,
                        error_code="INGESTION_JOB_NOT_FOUND",
                    )

                doc = self._doc_repo.get_by_id_or_raise(
                    session,
                    job_snapshot.source_document_id,
                    for_update=True,
                )
                job = self._job_repo.get_by_id(session, job_id, for_update=True)
                if job is None:
                    return JobExecutionOutcome(
                        status="skipped_conflict",
                        job_id=job_id,
                        source_document_id=doc.id,
                        job_type=None,
                        attempt_number=None,
                        error_code="INGESTION_JOB_NOT_FOUND",
                    )

                job_type = IngestionJobType(job.job_type)
                expected_claim_status = (
                    (IngestionJobStatus.PENDING.value, IngestionJobStatus.PROCESSING.value)
                    if reclaim_expired
                    else (IngestionJobStatus.PENDING.value,)
                )
                if job.status not in expected_claim_status:
                    return JobExecutionOutcome(
                        status="skipped_conflict",
                        job_id=job_id,
                        source_document_id=doc.id,
                        job_type=job_type,
                        attempt_number=job.attempt_number,
                        error_code="JOB_ALREADY_CLAIMED_OR_FINISHED",
                    )

                try:
                    validate_job_document_preconditions(job_type, doc, phase="claim")
                except InvalidJobDocumentStateError as exc:
                    safe_msg = (
                        sanitize_error_message(str(exc), max_length=500)
                        or "Invalid job/document state combination."
                    )
                    if job.status == IngestionJobStatus.PENDING.value:
                        failed_job = self._job_repo.fail_pending_invalid_job(
                            session,
                            job.id,
                            error_code="INVALID_JOB_DOCUMENT_STATE",
                            error_message=safe_msg,
                        )
                    else:
                        failed_job = self._lease_service.fail_job(
                            session,
                            job_id=job.id,
                            error_code="INVALID_JOB_DOCUMENT_STATE",
                            error_message=safe_msg,
                            reclaim_expired=True,
                        )
                    if failed_job is None:
                        return JobExecutionOutcome(
                            status="skipped_conflict",
                            job_id=job.id,
                            source_document_id=doc.id,
                            job_type=job_type,
                            attempt_number=job.attempt_number,
                            error_code="JOB_ALREADY_CLAIMED_OR_FINISHED",
                        )
                    self._audit_service.record_event(
                        session,
                        ingestion_job_id=failed_job.id,
                        event_type=IngestionEventType.FAILED,
                        event_status=IngestionEventStatus.FAILED,
                        message=safe_msg,
                        event_metadata={
                            "phase": "transaction_b_invalid_state",
                            "job_type": job_type.value,
                            "error_code": "INVALID_JOB_DOCUMENT_STATE",
                        },
                    )
                    session.commit()
                    logger.warning(
                        "Marked invalid job/document state terminally failed in Transaction B",
                        extra={
                            "job_id": str(failed_job.id),
                            "source_document_id": str(doc.id),
                            "job_type": job_type.value,
                            "worker_id": worker_id,
                            "error_code": "INVALID_JOB_DOCUMENT_STATE",
                        },
                    )
                    return JobExecutionOutcome(
                        status="failed",
                        job_id=failed_job.id,
                        source_document_id=doc.id,
                        job_type=job_type,
                        attempt_number=failed_job.attempt_number,
                        error_code="INVALID_JOB_DOCUMENT_STATE",
                        error_message=safe_msg,
                    )

                claimed_job = self._lease_service.claim_job(
                    session,
                    job_id=job_id,
                    worker_id=worker_id,
                    lease_duration_seconds=self._lease_duration_seconds,
                    reclaim_expired=reclaim_expired,
                )
                if job_type == IngestionJobType.INITIAL_INGESTION:
                    updated_doc = self._doc_repo.update_processing_status(
                        session,
                        doc.id,
                        processing_status=ProcessingStatus.PROCESSING,
                        expected_statuses=(ProcessingStatus.PENDING, ProcessingStatus.FAILED),
                    )
                    if updated_doc is None:
                        raise InvalidJobDocumentStateError(
                            "SourceDocument state changed concurrently before initial claim.",
                            error_code="INVALID_JOB_DOCUMENT_STATE",
                        )

                event_type = (
                    IngestionEventType.PREVIEW_REPAIR
                    if job_type == IngestionJobType.PREVIEW_REPAIR
                    else IngestionEventType.FILE_VALIDATION
                )
                self._audit_service.record_event(
                    session,
                    ingestion_job_id=claimed_job.id,
                    event_type=event_type,
                    event_status=IngestionEventStatus.STARTED,
                    message=f"Claimed {job_type.value} attempt {claimed_job.attempt_number}.",
                    event_metadata={
                        "phase": "job_claimed",
                        "job_type": job_type.value,
                        "worker_id": worker_id,
                        "attempt_number": claimed_job.attempt_number,
                    },
                )
                session.commit()
                assert claimed_job.lease_expires_at is not None
                return JobExecutionContext(
                    job_id=claimed_job.id,
                    source_document_id=doc.id,
                    job_type=job_type,
                    worker_id=worker_id,
                    attempt_number=claimed_job.attempt_number,
                    source_storage_key=doc.storage_key,
                    source_sha256=doc.sha256_checksum,
                    initial_lease_expires_at=claimed_job.lease_expires_at,
                    job_lock=job_lock,
                    prior_active_ingestion_job_id=doc.active_ingestion_job_id,
                    prior_committed_status=doc.last_committed_status,
                    prior_active_preview_generation=doc.active_preview_generation,
                    expected_page_count=doc.page_count,
                )
        except (LeaseOwnershipError, InvalidStateTransitionError, EntityNotFoundError) as exc:
            return JobExecutionOutcome(
                status="skipped_conflict",
                job_id=job_id,
                source_document_id=None,
                job_type=None,
                attempt_number=None,
                error_code=exc.error_code,
                error_message=str(exc),
            )
        except InvalidJobDocumentStateError as exc:
            logger.warning(
                "Rejected invalid job/document state combination in Transaction B",
                extra={
                    "job_id": str(job_id),
                    "worker_id": worker_id,
                    "error_code": exc.error_code,
                },
            )
            return JobExecutionOutcome(
                status="failed",
                job_id=job_id,
                source_document_id=None,
                job_type=None,
                attempt_number=None,
                error_code=exc.error_code,
                error_message=str(exc),
            )

    def _verify_permanent_source_pdf(self, context: JobExecutionContext) -> None:
        verification = self._storage.verify_permanent_file(
            context.source_storage_key,
            expected_sha256=context.source_sha256,
        )
        if not verification.exists:
            raise ProcessorExecutionError(
                "Permanent source PDF was not found during worker verification.",
                error_code="SOURCE_PDF_MISSING",
                retryable=False,
            )
        if not verification.checksum_matches:
            raise ProcessorExecutionError(
                "Permanent source PDF checksum did not match recorded SHA-256.",
                error_code="SOURCE_PDF_CHECKSUM_MISMATCH",
                retryable=False,
            )

    def _verify_generation_pre_commit(
        self,
        context: JobExecutionContext,
        result: ProcessorExecutionResult,
    ) -> None:
        if isinstance(result.page_count, bool) or result.page_count < 1:
            raise ProcessorExecutionError(
                "Processor page_count must be at least 1 before Transaction C.",
                error_code="INCOMPLETE_PAGE_COVERAGE",
                retryable=False,
            )

        if (
            context.job_type == IngestionJobType.PREVIEW_REPAIR
            and context.expected_page_count is not None
            and result.page_count != context.expected_page_count
        ):
            raise ProcessorExecutionError(
                "Preview repair page_count must match committed document page_count.",
                error_code="INCOMPLETE_PAGE_COVERAGE",
                retryable=False,
            )

        expected_pages = set(range(1, result.page_count + 1))
        seen_pages: set[int] = set()
        for spec in result.promoted_pages:
            page_num = spec.page_number
            if isinstance(page_num, bool) or not isinstance(page_num, int) or page_num < 1:
                raise ProcessorExecutionError(
                    "Promoted preview page_number must be a positive integer.",
                    error_code="INCOMPLETE_PAGE_COVERAGE",
                    retryable=False,
                )
            if page_num > result.page_count:
                raise ProcessorExecutionError(
                    "Promoted preview page_number exceeds page_count.",
                    error_code="INCOMPLETE_PAGE_COVERAGE",
                    retryable=False,
                )
            if page_num in seen_pages:
                raise ProcessorExecutionError(
                    "Processor returned duplicate promoted page numbers.",
                    error_code="INCOMPLETE_PAGE_COVERAGE",
                    retryable=False,
                )
            seen_pages.add(page_num)

        if seen_pages != expected_pages:
            raise ProcessorExecutionError(
                "Promoted preview generation does not cover pages {1..page_count}.",
                error_code="INCOMPLETE_PAGE_COVERAGE",
                retryable=False,
            )

        if context.job_type in (
            IngestionJobType.INITIAL_INGESTION,
            IngestionJobType.REINGESTION,
        ):
            seen_records: set[int] = set()
            for record in result.page_records:
                rec_page = record.page_number
                if (
                    isinstance(rec_page, bool)
                    or not isinstance(rec_page, int)
                    or rec_page < 1
                    or rec_page > result.page_count
                    or rec_page in seen_records
                ):
                    raise ProcessorExecutionError(
                        "Derived page_records contain invalid or duplicate page numbers.",
                        error_code="INCOMPLETE_PAGE_COVERAGE",
                        retryable=False,
                    )
                seen_records.add(rec_page)
            if seen_records != expected_pages:
                raise ProcessorExecutionError(
                    "Derived page_records do not cover pages {1..page_count}.",
                    error_code="INCOMPLETE_PAGE_COVERAGE",
                    retryable=False,
                )

        for spec in result.promoted_pages:
            inspection = self._storage.inspect_preview_generation_page(
                context.source_document_id,
                context.job_id,
                spec.page_number,
                expected_sha256=spec.sha256,
            )
            if (
                not inspection.exists
                or not inspection.is_valid_png
                or not inspection.checksum_matches
            ):
                raise ProcessorExecutionError(
                    "Preview generation verification failed before Transaction C commit.",
                    error_code="PREVIEW_VERIFICATION_FAILED",
                    retryable=True,
                )

    def _run_transaction_c(
        self,
        context: JobExecutionContext,
        result: ProcessorExecutionResult,
    ) -> None:
        try:
            with db_session(self._session_factory) as session:
                doc = self._doc_repo.get_by_id_or_raise(
                    session,
                    context.source_document_id,
                    for_update=True,
                )
                validate_job_document_preconditions(context.job_type, doc, phase="commit")

                # Fence with DB clock BEFORE altering derived tables or SourceDocument pointers.
                self._lease_service.complete_job(
                    session,
                    job_id=context.job_id,
                    worker_id=context.worker_id,
                )

                checksum_by_page = {spec.page_number: spec.sha256 for spec in result.promoted_pages}

                if context.job_type == IngestionJobType.INITIAL_INGESTION:
                    self._insert_page_records(
                        session,
                        source_document_id=doc.id,
                        job_id=context.job_id,
                        result=result,
                        checksum_by_page=checksum_by_page,
                    )
                    session.flush()
                    self._insert_derived_content(
                        session,
                        source_document_id=doc.id,
                        result=result,
                    )
                    updated_doc = self._doc_repo.update_committed_state(
                        session,
                        doc.id,
                        processing_status=result.target_status,
                        page_count=result.page_count,
                        active_ingestion_job_id=context.job_id,
                        last_committed_status=result.target_status,
                        active_preview_generation=str(context.job_id),
                        expected_statuses=(ProcessingStatus.PROCESSING,),
                    )
                elif context.job_type == IngestionJobType.REINGESTION:
                    self._purge_derived_content(session, source_document_id=doc.id)
                    session.flush()
                    self._insert_page_records(
                        session,
                        source_document_id=doc.id,
                        job_id=context.job_id,
                        result=result,
                        checksum_by_page=checksum_by_page,
                    )
                    session.flush()
                    self._insert_derived_content(
                        session,
                        source_document_id=doc.id,
                        result=result,
                    )
                    updated_doc = self._doc_repo.update_committed_state(
                        session,
                        doc.id,
                        processing_status=result.target_status,
                        page_count=result.page_count,
                        active_ingestion_job_id=context.job_id,
                        last_committed_status=result.target_status,
                        active_preview_generation=str(context.job_id),
                        expected_statuses=(
                            ProcessingStatus.COMPLETED,
                            ProcessingStatus.PARTIAL,
                            ProcessingStatus.DEGRADED,
                        ),
                    )
                else:
                    # Flow C (preview_repair): preserve active_ingestion_job_id & derived corpus;
                    # advance only active_preview_generation and restore processing_status.
                    assert doc.active_ingestion_job_id is not None
                    assert doc.last_committed_status is not None
                    self._update_repaired_page_metadata(
                        session,
                        source_document_id=doc.id,
                        job_id=context.job_id,
                        expected_page_count=doc.page_count or result.page_count,
                        checksum_by_page=checksum_by_page,
                    )
                    restored_status = ProcessingStatus(doc.last_committed_status)
                    updated_doc = self._doc_repo.update_committed_state(
                        session,
                        doc.id,
                        processing_status=restored_status,
                        active_ingestion_job_id=doc.active_ingestion_job_id,
                        last_committed_status=restored_status,
                        active_preview_generation=str(context.job_id),
                        expected_statuses=(ProcessingStatus.DEGRADED,),
                    )

                if updated_doc is None:
                    raise InvalidJobDocumentStateError(
                        "SourceDocument state failed conditional update during Transaction C.",
                        error_code="INVALID_JOB_DOCUMENT_STATE",
                    )

                if context.job_type in (
                    IngestionJobType.INITIAL_INGESTION,
                    IngestionJobType.REINGESTION,
                ):
                    regulation_version = session.get(
                        RegulationVersion,
                        doc.regulation_version_id,
                        populate_existing=True,
                    )
                    if regulation_version is not None:
                        self._fingerprint_service.sync_fingerprints_for_regulation(
                            session,
                            regulation_version.regulation_id,
                        )

                event_type = (
                    IngestionEventType.PREVIEW_REPAIR
                    if context.job_type == IngestionJobType.PREVIEW_REPAIR
                    else IngestionEventType.COMPLETED
                )
                self._audit_service.record_event(
                    session,
                    ingestion_job_id=context.job_id,
                    event_type=event_type,
                    event_status=IngestionEventStatus.SUCCEEDED,
                    message=f"Committed {context.job_type.value} generation cleanly.",
                    event_metadata={
                        "phase": "transaction_c_commit",
                        "job_type": context.job_type.value,
                        "target_status": updated_doc.processing_status,
                        "page_count": updated_doc.page_count,
                        "active_preview_generation": str(context.job_id),
                    },
                )
                session.commit()
        except (LeaseOwnershipError, InvalidJobDocumentStateError):
            raise
        except SQLAlchemyError as exc:
            outcome = self._inspect_transaction_c_outcome(context)
            if outcome == "committed":
                return
            if outcome == "uncommitted":
                raise ProcessorExecutionError(
                    "Transaction C did not commit after fresh verification.",
                    error_code="TRANSIENT_DB_ERROR",
                    retryable=True,
                ) from exc
            raise AmbiguousCommitOutcomeError(
                "Transaction C commit outcome remains unresolved; retry via reconciliation.",
                error_code="AMBIGUOUS_COMMIT_OUTCOME",
            ) from exc

    def _inspect_transaction_c_outcome(
        self,
        context: JobExecutionContext,
    ) -> Literal["committed", "uncommitted", "indeterminate"]:
        try:
            with self._session_factory() as verify_session:
                job = self._job_repo.get_by_id(
                    verify_session,
                    context.job_id,
                    populate_existing=True,
                )
                doc = self._doc_repo.get_by_id(
                    verify_session,
                    context.source_document_id,
                    populate_existing=True,
                )
                if (
                    job is not None
                    and doc is not None
                    and job.status == IngestionJobStatus.COMPLETED.value
                ):
                    if context.job_type == IngestionJobType.PREVIEW_REPAIR:
                        if (
                            doc.active_preview_generation == str(context.job_id)
                            and context.prior_active_ingestion_job_id is not None
                            and doc.active_ingestion_job_id == context.prior_active_ingestion_job_id
                            and doc.processing_status == context.prior_committed_status
                        ):
                            return "committed"
                    elif (
                        doc.active_ingestion_job_id == context.job_id
                        and doc.active_preview_generation == str(context.job_id)
                    ):
                        return "committed"
                if job is not None and job.status == IngestionJobStatus.PROCESSING.value:
                    return "uncommitted"
                return "indeterminate"
        except SQLAlchemyError:
            return "indeterminate"

    @staticmethod
    def _build_page_preview_metadata(
        existing_meta: dict[str, object] | None,
        *,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        sha256: str,
    ) -> dict[str, object]:
        updated = dict(existing_meta) if isinstance(existing_meta, dict) else {}
        updated["preview_generation"] = str(job_id)
        updated["preview_storage_key"] = preview_generation_page_relative_key(
            source_document_id,
            job_id,
            page_number,
        )
        updated["preview_sha256"] = sha256
        return updated

    def _insert_page_records(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        result: ProcessorExecutionResult,
        checksum_by_page: dict[int, str],
    ) -> None:
        for record in result.page_records:
            meta = self._build_page_preview_metadata(
                record.extraction_metadata,
                source_document_id=source_document_id,
                job_id=job_id,
                page_number=record.page_number,
                sha256=checksum_by_page[record.page_number],
            )
            page = DocumentPage(
                source_document_id=source_document_id,
                page_number=record.page_number,
                extraction_method=record.extraction_method.value,
                extracted_text=record.extracted_text,
                extraction_metadata=meta,
            )
            session.add(page)

    def _update_repaired_page_metadata(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        expected_page_count: int,
        checksum_by_page: dict[int, str],
    ) -> None:
        pages = self._doc_repo.list_pages(session, source_document_id)
        expected_pages = set(range(1, expected_page_count + 1))
        page_numbers = {page.page_number for page in pages}
        if page_numbers != expected_pages or set(checksum_by_page.keys()) != expected_pages:
            raise InvalidJobDocumentStateError(
                "Committed DocumentPage records do not cover expected pages for preview_repair.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        for page in pages:
            page.extraction_metadata = self._build_page_preview_metadata(
                page.extraction_metadata,
                source_document_id=source_document_id,
                job_id=job_id,
                page_number=page.page_number,
                sha256=checksum_by_page[page.page_number],
            )

    def _insert_derived_content(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
        result: ProcessorExecutionResult,
    ) -> None:
        if result.reconstructed is None or result.chunking is None:
            return
        if len(result.embedding_vectors) != len(result.chunking.chunks):
            raise ProcessorExecutionError(
                "Embedding count must match chunk count before Transaction C.",
                error_code="EMBEDDING_VALIDATION_FAILED",
                retryable=False,
            )
        if not result.embedding_model_name:
            raise ProcessorExecutionError(
                "Embedding model name is required before Transaction C.",
                error_code="EMBEDDING_VALIDATION_FAILED",
                retryable=False,
            )
        self._derived_content_repo.insert(
            session,
            source_document_id=source_document_id,
            reconstructed=result.reconstructed,
            chunks=result.chunking,
            embedding_vectors=result.embedding_vectors,
            embedding_model_name=result.embedding_model_name,
        )

    def _purge_derived_content(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
    ) -> None:
        """Delete derived corpus rows in strict reverse-FK order before replacement."""
        chunk_ids = select(Chunk.id).where(Chunk.source_document_id == source_document_id)
        session.execute(
            delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(chunk_ids)),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(ChunkElement).where(ChunkElement.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(Chunk).where(Chunk.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(Table).where(Table.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(Paragraph).where(Paragraph.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            update(Section)
            .where(Section.source_document_id == source_document_id)
            .values(parent_section_id=None),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(Section).where(Section.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )
        session.execute(
            delete(DocumentPage).where(DocumentPage.source_document_id == source_document_id),
            execution_options={"synchronize_session": False},
        )

    def _handle_failure_after_claim(
        self,
        context: JobExecutionContext,
        exc: Exception,
        *,
        job_lock: SentinelFileLock,
    ) -> JobExecutionOutcome:
        if context.is_ownership_lost:
            self._safe_cleanup_scratch(context.job_id, job_lock=job_lock)
            return JobExecutionOutcome(
                status="ownership_lost",
                job_id=context.job_id,
                source_document_id=context.source_document_id,
                job_type=context.job_type,
                attempt_number=context.attempt_number,
                error_code="LOST_LEASE_OWNERSHIP",
                error_message="Worker lost lease ownership before recording failure.",
            )

        error_code = getattr(exc, "error_code", None) or "PROCESSOR_EXECUTION_ERROR"
        safe_message = sanitize_error_message(str(exc), max_length=300) or "Ingestion job failed."

        try:
            with db_session(self._session_factory) as session:
                doc = self._doc_repo.get_by_id_or_raise(
                    session,
                    context.source_document_id,
                    for_update=True,
                )
                self._lease_service.fail_job(
                    session,
                    job_id=context.job_id,
                    worker_id=context.worker_id,
                    error_code=error_code,
                    error_message=safe_message,
                )
                if (
                    context.job_type == IngestionJobType.INITIAL_INGESTION
                    and doc.last_committed_status is None
                    and doc.active_ingestion_job_id is None
                ):
                    self._doc_repo.update_processing_status(
                        session,
                        doc.id,
                        processing_status=ProcessingStatus.FAILED,
                    )
                # Flow B / Flow C failures NEVER downgrade SourceDocument or drop committed corpus.

                self._audit_service.record_event(
                    session,
                    ingestion_job_id=context.job_id,
                    event_type=IngestionEventType.FAILED,
                    event_status=IngestionEventStatus.FAILED,
                    message=safe_message,
                    event_metadata={
                        "phase": "transaction_f_failure",
                        "job_type": context.job_type.value,
                        "error_code": error_code,
                    },
                )
                session.commit()
        except LeaseOwnershipError as fence_exc:
            self._safe_cleanup_scratch(context.job_id, job_lock=job_lock)
            return JobExecutionOutcome(
                status="ownership_lost",
                job_id=context.job_id,
                source_document_id=context.source_document_id,
                job_type=context.job_type,
                attempt_number=context.attempt_number,
                error_code=fence_exc.error_code,
                error_message=str(fence_exc),
            )

        self._safe_cleanup_scratch(context.job_id, job_lock=job_lock)
        logger.warning(
            "Ingestion job failed in Transaction F",
            extra={
                "job_id": str(context.job_id),
                "source_document_id": str(context.source_document_id),
                "job_type": context.job_type.value,
                "worker_id": context.worker_id,
                "attempt_number": context.attempt_number,
                "error_code": error_code,
            },
        )
        return JobExecutionOutcome(
            status="failed",
            job_id=context.job_id,
            source_document_id=context.source_document_id,
            job_type=context.job_type,
            attempt_number=context.attempt_number,
            error_code=error_code,
            error_message=safe_message,
        )

    def _safe_cleanup_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock,
    ) -> None:
        try:
            self._storage.cleanup_job_scratch(job_id, job_lock=job_lock)
        except StorageError:
            logger.warning(
                "Deferred scratch cleanup after failure",
                extra={"job_id": str(job_id), "error_code": "SCRATCH_CLEANUP_DEFERRED"},
            )
