"""Storage protocol contracts separating staging and permanent PDF operations."""

from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from studyreg.storage.schemas import (
    PermanentVerificationResult,
    PromotionResult,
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
