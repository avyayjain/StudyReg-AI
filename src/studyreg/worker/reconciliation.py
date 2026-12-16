"""Safe dry-run-capable reconciliation for leases, scratch, generations, and previews."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from studyreg.config.settings import Settings
from studyreg.db.session import db_session
from studyreg.models import (
    IngestionEventStatus,
    IngestionEventType,
    IngestionJobStatus,
    IngestionJobType,
    ProcessingStatus,
    UploadIntentStatus,
)
from studyreg.repositories.ingestion_job import IngestionJobRepository
from studyreg.repositories.source_document import SourceDocumentRepository
from studyreg.repositories.upload_intent import UploadIntentRepository
from studyreg.services.exceptions import (
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
)
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.services.upload_intent_service import UploadIntentLifecycleService
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.locking import DryRunLockStatus
from studyreg.storage.preview_generations import preview_generation_page_relative_key
from studyreg.storage.scanning import ResumableDirCursor, ResumableGenerationCursor
from studyreg.worker.retry import RetryAllocationService

logger = logging.getLogger("studyreg.worker.reconciliation")


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    """Structured summary of bounded reconciliation checks, skips, and mutations."""

    dry_run: bool
    grace_seconds: int
    batch_size: int
    expired_jobs_failed: tuple[uuid.UUID, ...]
    expired_jobs_contended: tuple[uuid.UUID, ...]
    scratch_cleaned: tuple[uuid.UUID, ...]
    scratch_skipped_active: tuple[uuid.UUID, ...]
    scratch_skipped_grace: tuple[uuid.UUID, ...]
    scratch_skipped_contended: tuple[uuid.UUID, ...]
    generations_cleaned: tuple[tuple[uuid.UUID, uuid.UUID], ...]
    generations_skipped_active: tuple[tuple[uuid.UUID, uuid.UUID], ...]
    generations_skipped_grace: tuple[tuple[uuid.UUID, uuid.UUID], ...]
    generations_skipped_contended: tuple[tuple[uuid.UUID, uuid.UUID], ...]
    degraded_documents_detected: tuple[uuid.UUID, ...]
    repair_jobs_scheduled: tuple[uuid.UUID, ...]
    upload_intents_reconciled_registered: tuple[uuid.UUID, ...]
    upload_intents_cleaned: tuple[uuid.UUID, ...]
    staged_uploads_cleaned: tuple[uuid.UUID, ...]
    staged_uploads_skipped_grace: tuple[uuid.UUID, ...]
    staged_uploads_skipped_contended: tuple[uuid.UUID, ...]
    scratch_examined: int = 0
    scratch_directories_opened: int = 0
    generations_examined: int = 0
    generations_directories_opened: int = 0
    committed_docs_examined: int = 0
    staged_uploads_examined: int = 0


def _parse_optional_uuid(raw_value: str | None) -> uuid.UUID | None:
    if raw_value is None:
        return None
    try:
        return uuid.UUID(raw_value)
    except (ValueError, TypeError):
        return None


class ReconciliationService:
    """Reconciles crashed workers, scratch files, unreferenced generations, and missing previews."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        storage: LocalDocumentStorage,
        settings: Settings | None = None,
        grace_seconds: int | None = None,
        batch_size: int | None = None,
        job_repo: IngestionJobRepository | None = None,
        doc_repo: SourceDocumentRepository | None = None,
        intent_repo: UploadIntentRepository | None = None,
        lease_service: IngestionJobLeaseService | None = None,
        audit_service: IngestionEventAuditService | None = None,
        retry_service: RetryAllocationService | None = None,
        upload_intent_service: UploadIntentLifecycleService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._default_grace = (
            grace_seconds
            if grace_seconds is not None
            else (settings.RECONCILIATION_GRACE_SECONDS if settings is not None else 3600)
        )
        self._default_batch = (
            batch_size
            if batch_size is not None
            else (settings.RECONCILIATION_BATCH_SIZE if settings is not None else 100)
        )
        if isinstance(self._default_grace, bool) or self._default_grace < 0:
            raise ValueError("grace_seconds must be a non-negative integer.")
        if isinstance(self._default_batch, bool) or self._default_batch < 1:
            raise ValueError("batch_size must be a positive integer.")

        self._job_repo = job_repo or IngestionJobRepository()
        self._doc_repo = doc_repo or SourceDocumentRepository()
        self._intent_repo = intent_repo or UploadIntentRepository()
        self._lease_service = lease_service or IngestionJobLeaseService(job_repo=self._job_repo)
        self._audit_service = audit_service or IngestionEventAuditService()
        self._retry_service = retry_service or RetryAllocationService(
            max_attempts=(settings.INGESTION_MAX_ATTEMPTS if settings is not None else 3),
            job_repo=self._job_repo,
            doc_repo=self._doc_repo,
            audit_service=self._audit_service,
        )
        self._upload_intent_service = upload_intent_service or UploadIntentLifecycleService(
            intent_repo=self._intent_repo,
            document_repo=self._doc_repo,
        )
        self._scratch_cursor = ResumableDirCursor()
        self._gen_cursor = ResumableGenerationCursor()
        self._doc_cursor_id: uuid.UUID | None = None
        self._upload_cursor = ResumableDirCursor()

    def close(self) -> None:
        """Close any open resumable directory handles cleanly."""
        self._scratch_cursor.close()
        self._gen_cursor.close()
        self._upload_cursor.close()

    def reset_cursors(self) -> None:
        """Close and reset all per-phase incremental scan cursors cleanly."""
        self.close()
        self._doc_cursor_id = None

    def __enter__(self) -> ReconciliationService:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def run_once(
        self,
        *,
        dry_run: bool = False,
        grace_seconds: int | None = None,
        batch_size: int | None = None,
        now_epoch: float | None = None,
        worker_id: str = "reconciler",
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> ReconciliationReport:
        """Run one bounded reconciliation pass; `dry_run=True` mutates neither DB nor disk."""
        effective_grace = self._default_grace if grace_seconds is None else grace_seconds
        effective_batch = self._default_batch if batch_size is None else batch_size
        if isinstance(effective_grace, bool) or effective_grace < 0:
            raise ValueError("grace_seconds must be a non-negative integer.")
        if isinstance(effective_batch, bool) or effective_batch < 1:
            raise ValueError("batch_size must be a positive integer.")
        effective_now = time.time() if now_epoch is None else float(now_epoch)

        expired_failed, expired_contended = self._reconcile_expired_leases(
            dry_run=dry_run,
            batch_size=effective_batch,
        )
        (
            scratch_cleaned,
            scratch_active,
            scratch_grace,
            scratch_contended,
            scratch_examined,
            scratch_directories_opened,
        ) = self._reconcile_orphan_job_scratch(
            dry_run=dry_run,
            grace_seconds=effective_grace,
            batch_size=effective_batch,
            now_epoch=effective_now,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )
        (
            gens_cleaned,
            gens_active,
            gens_grace,
            gens_contended,
            gens_examined,
            gens_directories_opened,
        ) = self._reconcile_unreferenced_generations(
            dry_run=dry_run,
            grace_seconds=effective_grace,
            batch_size=effective_batch,
            now_epoch=effective_now,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )
        degraded_docs, repair_jobs, docs_examined = self._reconcile_committed_previews(
            dry_run=dry_run,
            batch_size=effective_batch,
        )
        intents_registered, intents_cleaned = self._reconcile_expired_upload_intents(
            dry_run=dry_run,
            batch_size=effective_batch,
            worker_id=worker_id,
        )
        uploads_cleaned, uploads_grace, uploads_contended, uploads_examined = (
            self._reconcile_orphan_staged_uploads(
                dry_run=dry_run,
                grace_seconds=effective_grace,
                batch_size=effective_batch,
                now_epoch=effective_now,
                entry_budget=entry_budget,
            )
        )

        report = ReconciliationReport(
            dry_run=dry_run,
            grace_seconds=effective_grace,
            batch_size=effective_batch,
            expired_jobs_failed=tuple(expired_failed),
            expired_jobs_contended=tuple(expired_contended),
            scratch_cleaned=tuple(scratch_cleaned),
            scratch_skipped_active=tuple(scratch_active),
            scratch_skipped_grace=tuple(scratch_grace),
            scratch_skipped_contended=tuple(scratch_contended),
            generations_cleaned=tuple(gens_cleaned),
            generations_skipped_active=tuple(gens_active),
            generations_skipped_grace=tuple(gens_grace),
            generations_skipped_contended=tuple(gens_contended),
            degraded_documents_detected=tuple(degraded_docs),
            repair_jobs_scheduled=tuple(repair_jobs),
            upload_intents_reconciled_registered=tuple(intents_registered),
            upload_intents_cleaned=tuple(intents_cleaned),
            staged_uploads_cleaned=tuple(uploads_cleaned),
            staged_uploads_skipped_grace=tuple(uploads_grace),
            staged_uploads_skipped_contended=tuple(uploads_contended),
            scratch_examined=scratch_examined,
            scratch_directories_opened=scratch_directories_opened,
            generations_examined=gens_examined,
            generations_directories_opened=gens_directories_opened,
            committed_docs_examined=docs_examined,
            staged_uploads_examined=uploads_examined,
        )
        logger.info(
            "Completed reconciliation pass",
            extra={
                "dry_run": dry_run,
                "expired_jobs_failed": len(report.expired_jobs_failed),
                "scratch_examined": report.scratch_examined,
                "scratch_directories_opened": report.scratch_directories_opened,
                "scratch_cleaned": len(report.scratch_cleaned),
                "generations_examined": report.generations_examined,
                "generations_directories_opened": report.generations_directories_opened,
                "generations_cleaned": len(report.generations_cleaned),
                "committed_docs_examined": report.committed_docs_examined,
                "degraded_documents": len(report.degraded_documents_detected),
                "repair_jobs_scheduled": len(report.repair_jobs_scheduled),
                "staged_uploads_examined": report.staged_uploads_examined,
                "event": "reconciliation_pass",
            },
        )
        return report

    def _reconcile_expired_leases(
        self,
        *,
        dry_run: bool,
        batch_size: int,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
        failed_ids: list[uuid.UUID] = []
        contended_ids: list[uuid.UUID] = []

        with self._session_factory() as session:
            expired_jobs = self._lease_service.list_expired_jobs(session, limit=batch_size)

        for candidate in expired_jobs:
            if dry_run:
                probe_status = self._storage.probe_job_lock_read_only(candidate.id)
                if probe_status == DryRunLockStatus.UNCONTENDED_EXISTING:
                    failed_ids.append(candidate.id)
                else:
                    contended_ids.append(candidate.id)
                continue

            job_lock = self._storage.try_acquire_job_lock(candidate.id)
            if job_lock is None:
                contended_ids.append(candidate.id)
                continue
            try:
                try:
                    with db_session(self._session_factory) as session:
                        doc = self._doc_repo.get_by_id_or_raise(
                            session,
                            candidate.source_document_id,
                            for_update=True,
                        )
                        reclaimed = self._lease_service.fail_job(
                            session,
                            job_id=candidate.id,
                            error_code="WORKER_LEASE_EXPIRED",
                            error_message="Worker lease expired before completion.",
                            reclaim_expired=True,
                        )
                        if (
                            reclaimed.job_type == IngestionJobType.INITIAL_INGESTION.value
                            and doc.last_committed_status is None
                            and doc.active_ingestion_job_id is None
                        ):
                            self._doc_repo.update_processing_status(
                                session,
                                doc.id,
                                processing_status=ProcessingStatus.FAILED,
                            )
                        self._audit_service.record_event(
                            session,
                            ingestion_job_id=reclaimed.id,
                            event_type=IngestionEventType.RECONCILIATION,
                            event_status=IngestionEventStatus.WARNING,
                            message="Reclaimed expired processing job lease during reconciliation.",
                            event_metadata={
                                "phase": "expired_lease_reclaimed",
                                "job_type": reclaimed.job_type,
                                "attempt_number": reclaimed.attempt_number,
                            },
                        )
                        session.commit()
                    failed_ids.append(candidate.id)
                except LeaseOwnershipError:
                    continue
            finally:
                job_lock.release()

        return failed_ids, contended_ids

    def _is_job_scratch_active(self, job_id: uuid.UUID) -> bool:
        with self._session_factory() as session:
            job = self._job_repo.get_by_id(session, job_id, populate_existing=True)
            return job is not None and job.status in (
                IngestionJobStatus.PENDING.value,
                IngestionJobStatus.PROCESSING.value,
            )

    def _reconcile_orphan_job_scratch(
        self,
        *,
        dry_run: bool,
        grace_seconds: int,
        batch_size: int,
        now_epoch: float,
        entry_budget: int | None,
        directory_open_budget: int | None = None,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID], list[uuid.UUID], list[uuid.UUID], int, int]:
        cleaned: list[uuid.UUID] = []
        skipped_active: list[uuid.UUID] = []
        skipped_grace: list[uuid.UUID] = []
        skipped_contended: list[uuid.UUID] = []

        scan = self._storage.scan_job_scratch_batch(
            cursor=self._scratch_cursor,
            limit=batch_size,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )
        for job_id, mtime, subtree_complete in scan.entries:
            if not subtree_complete or (now_epoch - mtime) < grace_seconds:
                skipped_grace.append(job_id)
                continue
            if self._is_job_scratch_active(job_id):
                skipped_active.append(job_id)
                continue

            if dry_run:
                probe_status = self._storage.probe_job_lock_read_only(job_id)
                if probe_status == DryRunLockStatus.UNCONTENDED_EXISTING:
                    cleaned.append(job_id)
                else:
                    skipped_contended.append(job_id)
                continue

            job_lock = self._storage.try_acquire_job_lock(job_id)
            if job_lock is None:
                skipped_contended.append(job_id)
                continue
            try:
                if self._is_job_scratch_active(job_id):
                    skipped_active.append(job_id)
                    continue
                if self._storage.cleanup_job_scratch(job_id, job_lock=job_lock):
                    cleaned.append(job_id)
            finally:
                job_lock.release()

        return (
            cleaned,
            skipped_active,
            skipped_grace,
            skipped_contended,
            scan.entries_examined,
            scan.directories_opened,
        )

    def _is_generation_referenced_or_active(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> bool:
        with self._session_factory() as session:
            doc = self._doc_repo.get_by_id(session, source_document_id, populate_existing=True)
            # Governed by active preview pointer (not active_ingestion_job_id corpus provenance).
            if doc is not None and doc.active_preview_generation == str(job_id):
                return True
            job = self._job_repo.get_by_id(session, job_id, populate_existing=True)
            if job is not None and job.status in (
                IngestionJobStatus.PENDING.value,
                IngestionJobStatus.PROCESSING.value,
            ):
                return True
            return False

    def _reconcile_unreferenced_generations(
        self,
        *,
        dry_run: bool,
        grace_seconds: int,
        batch_size: int,
        now_epoch: float,
        entry_budget: int | None,
        directory_open_budget: int | None = None,
    ) -> tuple[
        list[tuple[uuid.UUID, uuid.UUID]],
        list[tuple[uuid.UUID, uuid.UUID]],
        list[tuple[uuid.UUID, uuid.UUID]],
        list[tuple[uuid.UUID, uuid.UUID]],
        int,
        int,
    ]:
        cleaned: list[tuple[uuid.UUID, uuid.UUID]] = []
        skipped_active: list[tuple[uuid.UUID, uuid.UUID]] = []
        skipped_grace: list[tuple[uuid.UUID, uuid.UUID]] = []
        skipped_contended: list[tuple[uuid.UUID, uuid.UUID]] = []

        scan = self._storage.scan_generation_batch(
            cursor=self._gen_cursor,
            limit=batch_size,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )
        for doc_id, job_id, mtime, subtree_complete in scan.entries:
            pair = (doc_id, job_id)
            if not subtree_complete or (now_epoch - mtime) < grace_seconds:
                skipped_grace.append(pair)
                continue
            if self._is_generation_referenced_or_active(doc_id, job_id):
                skipped_active.append(pair)
                continue

            if dry_run:
                probe_status = self._storage.probe_job_lock_read_only(job_id)
                if probe_status == DryRunLockStatus.UNCONTENDED_EXISTING:
                    cleaned.append(pair)
                else:
                    skipped_contended.append(pair)
                continue

            job_lock = self._storage.try_acquire_job_lock(job_id)
            if job_lock is None:
                skipped_contended.append(pair)
                continue
            try:
                if self._is_generation_referenced_or_active(doc_id, job_id):
                    skipped_active.append(pair)
                    continue
                if self._storage.cleanup_unreferenced_preview_generation(
                    doc_id,
                    job_id,
                    job_lock=job_lock,
                ):
                    cleaned.append(pair)
            finally:
                job_lock.release()

        return (
            cleaned,
            skipped_active,
            skipped_grace,
            skipped_contended,
            scan.entries_examined,
            scan.directories_opened,
        )

    def _inspect_committed_document_previews(
        self,
        doc_id: uuid.UUID,
        active_generation_raw: str | None,
        page_count: int | None,
    ) -> tuple[str | None, bool]:
        """Verify complete page coverage, metadata, and preview PNG files.

        Returns `(failure_reason, can_schedule_preview_repair)`.
        """
        gen_uuid = _parse_optional_uuid(active_generation_raw)
        if gen_uuid is None:
            return "Active preview generation pointer is invalid.", True

        if page_count is None or page_count < 1:
            return "Committed document has invalid or missing page_count.", False

        expected_pages = set(range(1, page_count + 1))
        with self._session_factory() as session:
            pages = self._doc_repo.list_pages(session, doc_id)

        page_by_num = {page.page_number: page for page in pages}
        if set(page_by_num.keys()) != expected_pages:
            return (
                "Committed DocumentPage records do not cover expected pages {1..page_count}.",
                False,
            )

        if not self._storage.preview_generation_exists(doc_id, gen_uuid):
            return "Active committed preview generation directory is missing.", True

        for page_num in range(1, page_count + 1):
            page = page_by_num[page_num]
            meta = page.extraction_metadata if isinstance(page.extraction_metadata, dict) else {}
            if "preview_generation" in meta and meta.get("preview_generation") != str(gen_uuid):
                return (
                    f"Page {page_num} preview_generation metadata mismatches active generation.",
                    True,
                )
            expected_key = preview_generation_page_relative_key(doc_id, gen_uuid, page_num)
            if "preview_storage_key" in meta and meta.get("preview_storage_key") != expected_key:
                return (
                    f"Page {page_num} preview_storage_key metadata mismatches active generation.",
                    True,
                )

            expected_sha = meta.get("preview_sha256")
            inspection = self._storage.inspect_preview_generation_page(
                doc_id,
                gen_uuid,
                page_num,
                expected_sha256=expected_sha if isinstance(expected_sha, str) else None,
            )
            if not inspection.exists:
                return f"Committed preview PNG missing for page {page_num}.", True
            if not inspection.is_valid_png:
                return f"Committed preview PNG structure invalid for page {page_num}.", True
            if inspection.checksum_matches is False:
                return f"Committed preview PNG checksum mismatch for page {page_num}.", True

        return None, False

    def _has_active_reingestion(self, doc_id: uuid.UUID) -> bool:
        with self._session_factory() as session:
            jobs = self._job_repo.list_for_document(session, doc_id)
        return any(
            job.job_type == IngestionJobType.REINGESTION.value
            and job.status
            in (
                IngestionJobStatus.PENDING.value,
                IngestionJobStatus.PROCESSING.value,
            )
            for job in jobs
        )

    def _mark_incomplete_pages_degraded(self, *, doc_id: uuid.UUID, reason: str) -> None:
        with db_session(self._session_factory) as session:
            doc = self._doc_repo.get_by_id_or_raise(session, doc_id, for_update=True)
            if doc.processing_status != ProcessingStatus.DEGRADED.value:
                self._doc_repo.update_processing_status(
                    session,
                    doc.id,
                    processing_status=ProcessingStatus.DEGRADED,
                )
            logger.warning(
                "Marked committed document with incomplete page records degraded",
                extra={
                    "source_document_id": str(doc_id),
                    "reason": reason,
                    "error_code": "INCOMPLETE_PAGE_COVERAGE",
                },
            )
            session.commit()

    def _reconcile_committed_previews(
        self,
        *,
        dry_run: bool,
        batch_size: int,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID], int]:
        degraded_docs: list[uuid.UUID] = []
        repair_jobs: list[uuid.UUID] = []

        with self._session_factory() as session:
            docs = self._doc_repo.list_committed_documents(
                session,
                after_id=self._doc_cursor_id,
                limit=batch_size,
            )

        if not docs:
            self._doc_cursor_id = None
            return degraded_docs, repair_jobs, 0

        self._doc_cursor_id = docs[-1].id if len(docs) >= batch_size else None

        for doc in docs:
            failure_reason, can_repair_previews = self._inspect_committed_document_previews(
                doc.id,
                doc.active_preview_generation,
                doc.page_count,
            )
            if failure_reason is None:
                continue

            if self._has_active_reingestion(doc.id):
                continue

            degraded_docs.append(doc.id)
            if dry_run:
                continue

            if not can_repair_previews:
                self._mark_incomplete_pages_degraded(doc_id=doc.id, reason=failure_reason)
                continue

            with db_session(self._session_factory) as session:
                scheduled = self._retry_service.schedule_preview_repair_job(
                    session,
                    source_document_id=doc.id,
                    reason=failure_reason,
                    mark_degraded=True,
                    if_not_active=True,
                )
                if scheduled is not None:
                    repair_jobs.append(scheduled.id)
                    self._audit_service.record_event(
                        session,
                        ingestion_job_id=scheduled.id,
                        event_type=IngestionEventType.RECONCILIATION,
                        event_status=IngestionEventStatus.WARNING,
                        message=failure_reason,
                        event_metadata={
                            "phase": "missing_or_corrupt_preview_detected",
                            "source_document_id": str(doc.id),
                        },
                    )
                session.commit()

        return degraded_docs, repair_jobs, len(docs)

    def _reconcile_expired_upload_intents(
        self,
        *,
        dry_run: bool,
        batch_size: int,
        worker_id: str,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
        if dry_run:
            return [], []

        reconciled_registered: list[uuid.UUID] = []
        cleaned_intents: list[uuid.UUID] = []

        with self._session_factory() as session:
            expired_intents = self._intent_repo.list_expired_leases(session, limit=batch_size)

        for intent in expired_intents:
            if intent.status == UploadIntentStatus.PROMOTING.value:
                try:
                    with db_session(self._session_factory) as session:
                        self._upload_intent_service.reconcile_registered_from_existing_document(
                            session,
                            upload_id=intent.id,
                        )
                        session.commit()
                    self._storage.try_cleanup_staged_payload(intent.id)
                    reconciled_registered.append(intent.id)
                    continue
                except (RegistrationIntegrityError, ServiceError):
                    pass

            try:
                with db_session(self._session_factory) as session:
                    db_now = session.scalar(select(func.now()))
                    assert db_now is not None
                    self._upload_intent_service.transition_to_cleanup_pending(
                        session,
                        upload_id=intent.id,
                        worker_id=worker_id,
                        lease_expires_at=db_now + timedelta(seconds=120),
                        claim_if_expired=True,
                    )
                    session.commit()
            except ServiceError:
                continue

            cleanup_result = self._storage.try_cleanup_staged_payload(intent.id)
            if cleanup_result is None:
                continue

            try:
                with db_session(self._session_factory) as session:
                    self._upload_intent_service.mark_cleaned(
                        session,
                        upload_id=intent.id,
                        worker_id=worker_id,
                    )
                    session.commit()
                cleaned_intents.append(intent.id)
            except ServiceError:
                continue

        return reconciled_registered, cleaned_intents

    def _is_upload_intent_active(self, upload_id: uuid.UUID) -> bool:
        with self._session_factory() as session:
            intent = self._intent_repo.get_by_id(session, upload_id, populate_existing=True)
            if intent is None:
                return False
            if intent.status in (
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ):
                db_now = session.scalar(select(func.now()))
                assert db_now is not None
                return intent.lease_expires_at is None or intent.lease_expires_at > db_now
            return False

    def _reconcile_orphan_staged_uploads(
        self,
        *,
        dry_run: bool,
        grace_seconds: int,
        batch_size: int,
        now_epoch: float,
        entry_budget: int | None,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID], list[uuid.UUID], int]:
        cleaned: list[uuid.UUID] = []
        skipped_grace: list[uuid.UUID] = []
        skipped_contended: list[uuid.UUID] = []

        scan = self._storage.scan_staged_upload_batch(
            cursor=self._upload_cursor,
            limit=batch_size,
            entry_budget=entry_budget,
        )
        for upload_id, mtime in scan.entries:
            if (now_epoch - mtime) < grace_seconds:
                skipped_grace.append(upload_id)
                continue
            if self._is_upload_intent_active(upload_id):
                skipped_contended.append(upload_id)
                continue

            if dry_run:
                probe_status = self._storage.probe_upload_lock_read_only(upload_id)
                if probe_status == DryRunLockStatus.UNCONTENDED_EXISTING:
                    cleaned.append(upload_id)
                else:
                    skipped_contended.append(upload_id)
                continue

            upload_lock = self._storage.try_acquire_upload_lock(upload_id)
            if upload_lock is None:
                skipped_contended.append(upload_id)
                continue
            try:
                if self._is_upload_intent_active(upload_id):
                    skipped_contended.append(upload_id)
                    continue
                if self._storage.try_cleanup_staged_payload(
                    upload_id,
                    upload_lock=upload_lock,
                ):
                    cleaned.append(upload_id)
            finally:
                upload_lock.release()

        return cleaned, skipped_grace, skipped_contended, scan.entries_examined
