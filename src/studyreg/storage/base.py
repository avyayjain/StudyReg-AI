"""Storage protocol contracts separating staging and permanent PDF operations."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Protocol, runtime_checkable

from studyreg.storage.locking import DryRunLockStatus, SentinelFileLock
from studyreg.storage.scanning import (
    BoundedGenerationScanResult,
    BoundedScratchScanResult,
    BoundedUploadScanResult,
    ResumableDirCursor,
    ResumableGenerationCursor,
)
from studyreg.storage.schemas import (
    GenerationPageResult,
    PermanentVerificationResult,
    PreviewPageInspection,
    PromotionResult,
    StagedPreviewResult,
    StagedUploadMetadata,
    StagingWriteResult,
)


@runtime_checkable
class UploadStagingSession(Protocol):
    """Protocol representing an active, exclusively locked upload staging session."""

    @property
    def upload_id(self) -> uuid.UUID:
        """Return the server-generated upload identifier."""

    @property
    def metadata(self) -> StagedUploadMetadata:
        """Return current metadata snapshot for this staged upload."""

    def write_chunk(self, data: bytes) -> StagingWriteResult:
        """Write an incremental byte chunk, updating size limit and SHA-256 state."""

    def finalize(self, *, require_pdf_header: bool = True) -> StagedUploadMetadata:
        """Flush/sync the staged payload, validate PDF header if required, and freeze writes."""

    def cleanup_payload(self) -> bool:
        """Delete the `.tmp` payload safely without deleting `.lock` or permanent files."""

    def close(self) -> None:
        """Flush/close the payload stream and release the exclusive upload lock."""

    def __enter__(self) -> UploadStagingSession: ...

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None: ...


@runtime_checkable
class DocumentStorage(Protocol):
    """Protocol for secure upload staging and immutable permanent PDF storage."""

    def create_staging_session(
        self,
        upload_id: uuid.UUID | None = None,
        *,
        max_bytes: int | None = None,
    ) -> UploadStagingSession:
        """Create and exclusively lock a temporary upload staging session."""

    def write_staging_chunk(
        self,
        session: UploadStagingSession,
        data: bytes,
    ) -> StagingWriteResult:
        """Stream a chunk into an open upload staging session."""

    def finalize_staging_session(
        self,
        session: UploadStagingSession,
        *,
        require_pdf_header: bool = True,
    ) -> StagedUploadMetadata:
        """Finalize and validate a staged upload session."""

    def read_staged_metadata(
        self,
        target: UploadStagingSession | uuid.UUID,
    ) -> StagedUploadMetadata:
        """Read metadata for an open session or staged upload UUID."""

    def promote_staged_upload(
        self,
        session: UploadStagingSession,
        *,
        storage_key: str,
        expected_sha256: str | None = None,
        cleanup_staged_payload: bool = True,
    ) -> PromotionResult:
        """Promote a finalized staged payload to an immutable permanent storage key."""

    def verify_permanent_file(
        self,
        storage_key: str,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        """Verify an existing permanent PDF against an expected SHA-256 digest."""

    def cleanup_staged_payload(self, upload_id: uuid.UUID) -> bool:
        """Safely remove an uncontended temporary `.tmp` upload payload."""

    def permanent_file_exists(self, storage_key: str) -> bool:
        """Check whether a regular permanent file exists for `storage_key`."""

    def resolve_permanent_file_path(self, storage_key: str) -> Path:
        """Resolve an immutable source PDF path for read-only processing."""

    def acquire_job_lock(self, job_id: uuid.UUID) -> SentinelFileLock:
        """Acquire exclusive non-blocking `TEMP_STORAGE_DIR/jobs/{job_id}.lock`."""

    def try_acquire_job_lock(self, job_id: uuid.UUID) -> SentinelFileLock | None:
        """Attempt non-blocking `jobs/{job_id}.lock` acquisition, returning None if contended."""

    def create_job_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock,
    ) -> str:
        """Initialize isolated scratch subdirectories under `TEMP_STORAGE_DIR/jobs/{job_id}/`."""

    def stage_page_preview(
        self,
        job_id: uuid.UUID,
        page_number: int,
        data: bytes,
        *,
        job_lock: SentinelFileLock,
        require_png_header: bool = False,
    ) -> StagedPreviewResult:
        """Stage a 150 DPI page preview PNG inside job scratch."""

    def cleanup_job_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Safely remove `TEMP_STORAGE_DIR/jobs/{job_id}/` when lock ownership permits."""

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

    def verify_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        """Verify an immutable preview generation PNG against `expected_sha256`."""

    def read_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
    ) -> bytes:
        """Read bytes of a committed preview generation PNG safely."""

    def cleanup_unreferenced_preview_generation(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Safely remove an unreferenced generation only if its per-job lock is uncontended."""

    def inspect_preview_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str | None = None,
    ) -> PreviewPageInspection:
        """Inspect existence, PNG magic header, and optional SHA-256 of a generation page."""

    def list_job_scratch_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing `jobs/{job_id}/` scratch directories as `(job_id, mtime)`."""

    def list_preview_generations(self) -> list[tuple[uuid.UUID, uuid.UUID, float]]:
        """List preview generations as `(source_document_id, job_id, mtime)`."""

    def list_staged_upload_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing staged `.tmp` upload payloads as `(upload_id, mtime)`."""

    def try_acquire_upload_lock(self, upload_id: uuid.UUID) -> SentinelFileLock | None:
        """Attempt non-blocking acquisition of `uploads/{upload_id}.lock`."""

    def try_cleanup_staged_payload(
        self,
        upload_id: uuid.UUID,
        *,
        upload_lock: SentinelFileLock | None = None,
    ) -> bool | None:
        """Attempt non-blocking staged `.tmp` cleanup; return None if lock is held."""

    def probe_job_lock_read_only(self, job_id: uuid.UUID) -> DryRunLockStatus:
        """Non-mutating probe of an existing per-job sentinel lock."""

    def probe_upload_lock_read_only(self, upload_id: uuid.UUID) -> DryRunLockStatus:
        """Non-mutating probe of an existing per-upload sentinel lock."""

    def scan_job_scratch_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedScratchScanResult:
        """Incrementally examine up to `limit` scratch dirs within entry and open budgets."""

    def scan_generation_batch(
        self,
        *,
        cursor: ResumableGenerationCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedGenerationScanResult:
        """Incrementally examine up to `limit` generations within entry and open budgets."""

    def scan_staged_upload_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
    ) -> BoundedUploadScanResult:
        """Incrementally examine up to `limit` `.tmp` files and at most `entry_budget` entries."""
