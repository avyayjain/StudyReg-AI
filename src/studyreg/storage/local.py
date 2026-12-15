"""Local filesystem DocumentStorage implementation using configured Settings paths."""

from __future__ import annotations

import uuid
from pathlib import Path

from studyreg.storage.base import UploadStagingSession
from studyreg.storage.exceptions import InvalidUploadError
from studyreg.storage.paths import ensure_safe_root_directory
from studyreg.storage.permanent import PermanentDocumentStore
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    PermanentVerificationResult,
    PromotionResult,
    StagedUploadMetadata,
    StagingWriteResult,
)
from studyreg.storage.staging import LocalUploadStagingSession, UploadStagingManager


class LocalDocumentStorage:
    """Local filesystem storage combining upload staging and immutable permanent PDFs."""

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
