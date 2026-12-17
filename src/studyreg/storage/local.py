"""Local filesystem DocumentStorage implementation using configured Settings paths."""

from __future__ import annotations

import uuid
from pathlib import Path

from studyreg.storage.base import UploadStagingSession
from studyreg.storage.exceptions import InvalidUploadError
from studyreg.storage.job_scratch import JobScratchManager
from studyreg.storage.locking import (
    DryRunLockStatus,
    SentinelFileLock,
    acquire_job_sentinel_lock,
    probe_job_sentinel_lock_read_only,
    try_acquire_job_sentinel_lock,
)
from studyreg.storage.paths import ensure_safe_root_directory
from studyreg.storage.permanent import PermanentDocumentStore
from studyreg.storage.preview_generations import PreviewGenerationStore
from studyreg.storage.scanning import (
    BoundedGenerationScanResult,
    BoundedScratchScanResult,
    BoundedUploadScanResult,
    ResumableDirCursor,
    ResumableGenerationCursor,
)
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    GenerationPageResult,
    PermanentVerificationResult,
    PreviewPageInspection,
    PromotionResult,
    StagedPreviewResult,
    StagedUploadMetadata,
    StagingWriteResult,
)
from studyreg.storage.staging import LocalUploadStagingSession, UploadStagingManager


class LocalDocumentStorage:
    """Local filesystem storage combining staging, job scratch, PDFs, and preview generations."""

    def __init__(
        self,
        *,
        data_dir: Path,
        document_storage_dir: Path,
        temp_storage_dir: Path,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    ) -> None:
        self._data_dir = data_dir
        self._document_storage_dir = document_storage_dir
        self._temp_storage_dir = temp_storage_dir
        self._staging = UploadStagingManager(
            temp_storage_dir,
            max_upload_bytes=max_upload_bytes,
        )
        self._permanent = PermanentDocumentStore(
            document_storage_dir,
            fallback_lock_dir=temp_storage_dir / "locks",
        )
        self._job_scratch = JobScratchManager(temp_storage_dir)
        self._preview_generations = PreviewGenerationStore(
            data_dir,
            temp_storage_dir=temp_storage_dir,
        )

    @property
    def max_upload_bytes(self) -> int:
        return self._staging.max_upload_bytes

    def ensure_storage_roots(self) -> None:
        """Validate and initialize configured DATA_DIR, DOCUMENT_STORAGE_DIR, TEMP_STORAGE_DIR."""
        ensure_safe_root_directory(self._data_dir, label="DATA_DIR")
        ensure_safe_root_directory(self._document_storage_dir, label="DOCUMENT_STORAGE_DIR")
        ensure_safe_root_directory(self._temp_storage_dir, label="TEMP_STORAGE_DIR")

    def create_staging_session(
        self,
        upload_id: uuid.UUID | None = None,
        *,
        max_bytes: int | None = None,
    ) -> LocalUploadStagingSession:
        """Create and exclusively lock a temporary PDF upload staging session."""
        return self._staging.create_session(upload_id=upload_id, max_bytes=max_bytes)

    def write_staging_chunk(
        self,
        session: UploadStagingSession,
        data: bytes,
    ) -> StagingWriteResult:
        """Write an incremental byte chunk to `session`."""
        return session.write_chunk(data)

    def finalize_staging_session(
        self,
        session: UploadStagingSession,
        *,
        require_pdf_header: bool = True,
    ) -> StagedUploadMetadata:
        """Finalize and validate a staged upload session."""
        return session.finalize(require_pdf_header=require_pdf_header)

    def read_staged_metadata(
        self,
        target: UploadStagingSession | uuid.UUID,
    ) -> StagedUploadMetadata:
        """Read metadata for an open session or inspect a staged upload UUID on disk."""
        if isinstance(target, uuid.UUID):
            return self._staging.read_metadata(target)
        return target.metadata

    def promote_staged_upload(
        self,
        session: UploadStagingSession,
        *,
        storage_key: str,
        expected_sha256: str | None = None,
        cleanup_staged_payload: bool = True,
    ) -> PromotionResult:
        """Promote a finalized upload to `storage_key` safely across same/different volumes."""
        if not isinstance(session, LocalUploadStagingSession):
            raise InvalidUploadError("Unsupported staging session for local storage promotion.")

        meta = session.metadata
        if not meta.finalized:
            raise InvalidUploadError("Upload must be finalized before promotion.")
        if not meta.payload_exists:
            raise InvalidUploadError("Staged upload payload does not exist.")

        result = self._permanent.promote_staged_file(
            upload_id=meta.upload_id,
            staged_path=session.payload_path,
            staged_size_bytes=meta.size_bytes,
            staged_sha256=meta.sha256,
            target_storage_key=storage_key,
            expected_sha256=expected_sha256,
        )
        if cleanup_staged_payload:
            session.cleanup_payload()
        return result

    def verify_permanent_file(
        self,
        storage_key: str,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        """Verify an existing permanent source PDF against an expected SHA-256."""
        return self._permanent.verify(storage_key, expected_sha256=expected_sha256)

    def cleanup_staged_payload(self, upload_id: uuid.UUID) -> bool:
        """Remove an uncontended temporary `.tmp` payload without touching permanent PDFs."""
        return self._staging.cleanup_uncontended_payload(upload_id)

    def permanent_file_exists(self, storage_key: str) -> bool:
        """Return True iff `storage_key` exists as a regular file in permanent storage."""
        return self._permanent.exists(storage_key)

    def resolve_permanent_file_path(self, storage_key: str) -> Path:
        """Resolve an existing immutable source PDF path for read-only processor use."""
        return self._permanent.resolve_path(storage_key)

    def acquire_job_lock(self, job_id: uuid.UUID) -> SentinelFileLock:
        """Acquire exclusive non-blocking `TEMP_STORAGE_DIR/jobs/{job_id}.lock`."""
        return acquire_job_sentinel_lock(self._temp_storage_dir, job_id)

    def try_acquire_job_lock(self, job_id: uuid.UUID) -> SentinelFileLock | None:
        """Attempt non-blocking `jobs/{job_id}.lock` acquisition, returning None if contended."""
        return try_acquire_job_sentinel_lock(self._temp_storage_dir, job_id)

    def create_job_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock,
    ) -> str:
        """Initialize isolated scratch directories under `TEMP_STORAGE_DIR/jobs/{job_id}/`."""
        return self._job_scratch.initialize_workspace(job_id, job_lock=job_lock)

    def write_job_ocr_scratch(
        self,
        job_id: uuid.UUID,
        relative_filename: str,
        data: bytes,
        *,
        job_lock: SentinelFileLock,
    ) -> str:
        """Write temporary OCR artifact inside `jobs/{job_id}/ocr_scratch/`."""
        return self._job_scratch.write_ocr_scratch_file(
            job_id,
            relative_filename,
            data,
            job_lock=job_lock,
        )

    def remove_job_ocr_scratch(
        self,
        job_id: uuid.UUID,
        relative_filename: str,
        *,
        job_lock: SentinelFileLock,
    ) -> bool:
        """Remove a per-page OCR scratch file inside `jobs/{job_id}/ocr_scratch/`."""
        return self._job_scratch.remove_ocr_scratch_file(
            job_id,
            relative_filename,
            job_lock=job_lock,
        )

    def stage_page_preview(
        self,
        job_id: uuid.UUID,
        page_number: int,
        data: bytes,
        *,
        job_lock: SentinelFileLock,
        require_png_header: bool = False,
    ) -> StagedPreviewResult:
        """Stage a 150 DPI page preview PNG inside `jobs/{job_id}/pages_staging/`."""
        return self._job_scratch.stage_page_preview(
            job_id,
            page_number,
            data,
            job_lock=job_lock,
            require_png_header=require_png_header,
        )

    def job_scratch_exists(self, job_id: uuid.UUID) -> bool:
        """Return True iff `TEMP_STORAGE_DIR/jobs/{job_id}/` exists."""
        return self._job_scratch.workspace_exists(job_id)

    def cleanup_job_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Safely delete `TEMP_STORAGE_DIR/jobs/{job_id}/` without removing PDFs or locks."""
        return self._job_scratch.cleanup_job_scratch(job_id, job_lock=job_lock)

    def promote_staged_page_preview(
        self,
        *,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        expected_sha256: str | None = None,
        job_lock: SentinelFileLock,
    ) -> GenerationPageResult:
        """Promote a staged preview PNG into immutable `generations/{job_id}/` without overwrite."""
        staged_path = self._job_scratch.resolve_staged_preview_path(job_id, page_number)
        return self._preview_generations.promote_staged_page(
            source_document_id=source_document_id,
            job_id=job_id,
            page_number=page_number,
            staged_path=staged_path,
            expected_sha256=expected_sha256,
            job_lock=job_lock,
        )

    def preview_generation_exists(self, source_document_id: uuid.UUID, job_id: uuid.UUID) -> bool:
        """Return True iff `DATA_DIR/pages/{source_document_id}/generations/{job_id}/` exists."""
        return self._preview_generations.generation_exists(source_document_id, job_id)

    def verify_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        """Verify an immutable preview generation PNG against `expected_sha256`."""
        return self._preview_generations.verify_generation_page(
            source_document_id,
            job_id,
            page_number,
            expected_sha256=expected_sha256,
        )

    def read_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
    ) -> bytes:
        """Read bytes of a committed preview generation PNG safely."""
        return self._preview_generations.read_generation_page(
            source_document_id,
            job_id,
            page_number,
        )

    def cleanup_unreferenced_preview_generation(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Remove an unreferenced preview generation only if `jobs/{job_id}.lock` is held/free."""
        return self._preview_generations.cleanup_unreferenced_generation(
            source_document_id,
            job_id,
            job_lock=job_lock,
        )

    def inspect_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str | None = None,
    ) -> PreviewPageInspection:
        """Inspect existence, PNG magic header, and optional SHA-256 of a generation page."""
        return self._preview_generations.inspect_generation_page(
            source_document_id,
            job_id,
            page_number,
            expected_sha256=expected_sha256,
        )

    def list_job_scratch_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing `jobs/{job_id}/` scratch directories as `(job_id, mtime)`."""
        return self._job_scratch.list_job_scratch_entries()

    def list_preview_generations(self) -> list[tuple[uuid.UUID, uuid.UUID, float]]:
        """List preview generations as `(source_document_id, job_id, mtime)`."""
        return self._preview_generations.list_generation_entries()

    def list_staged_upload_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing staged `.tmp` upload payloads as `(upload_id, mtime)`."""
        return self._staging.list_staged_payload_entries()

    def try_acquire_upload_lock(self, upload_id: uuid.UUID) -> SentinelFileLock | None:
        """Attempt non-blocking acquisition of `uploads/{upload_id}.lock`."""
        return self._staging.try_acquire_lock(upload_id)

    def try_cleanup_staged_payload(
        self,
        upload_id: uuid.UUID,
        *,
        upload_lock: SentinelFileLock | None = None,
    ) -> bool | None:
        """Attempt non-blocking staged `.tmp` cleanup; return None if lock is held."""
        return self._staging.try_cleanup_uncontended_payload(upload_id, upload_lock=upload_lock)

    def probe_job_lock_read_only(self, job_id: uuid.UUID) -> DryRunLockStatus:
        """Inspect `jobs/{job_id}.lock` without creating sentinel files or directories."""
        return probe_job_sentinel_lock_read_only(self._temp_storage_dir, job_id)

    def probe_upload_lock_read_only(self, upload_id: uuid.UUID) -> DryRunLockStatus:
        """Inspect `uploads/{upload_id}.lock` without creating sentinel files or directories."""
        return self._staging.probe_lock_read_only(upload_id)

    def scan_job_scratch_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedScratchScanResult:
        """Incrementally examine up to `limit` scratch dirs within entry and open budgets."""
        return self._job_scratch.scan_job_scratch_batch(
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )

    def scan_generation_batch(
        self,
        *,
        cursor: ResumableGenerationCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedGenerationScanResult:
        """Incrementally examine up to `limit` generations within entry and open budgets."""
        return self._preview_generations.scan_generation_batch(
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )

    def scan_staged_upload_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
    ) -> BoundedUploadScanResult:
        """Incrementally examine up to `limit` `.tmp` files and at most `entry_budget` entries."""
        return self._staging.scan_staged_payload_batch(
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
        )
