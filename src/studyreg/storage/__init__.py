"""Secure local filesystem storage for staged PDF uploads and permanent documents."""

from __future__ import annotations

from studyreg.storage.base import DocumentStorage, UploadStagingSession
from studyreg.storage.exceptions import (
    ChecksumMismatchError,
    InvalidUploadError,
    StorageConfigurationError,
    StorageError,
    StorageIOError,
    StoragePathError,
    UploadLockError,
    UploadSizeLimitError,
)
from studyreg.storage.factory import create_document_storage
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.locking import (
    DryRunLockStatus,
    SentinelFileLock,
    acquire_job_sentinel_lock,
    try_acquire_job_sentinel_lock,
)
from studyreg.storage.png import build_minimal_valid_png_bytes, validate_png_file
from studyreg.storage.scanning import (
    BoundedGenerationScanResult,
    BoundedScratchScanResult,
    BoundedUploadScanResult,
    ResumableDirCursor,
    ResumableGenerationCursor,
)
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    PDF_MAGIC_HEADER,
    PNG_MAGIC_HEADER,
    GenerationPageResult,
    PermanentVerificationResult,
    PreviewPageInspection,
    PromotionResult,
    PromotionStatus,
    StagedPreviewResult,
    StagedUploadMetadata,
    StagingWriteResult,
)

__all__ = [
    "BoundedGenerationScanResult",
    "BoundedScratchScanResult",
    "BoundedUploadScanResult",
    "ChecksumMismatchError",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "DocumentStorage",
    "DryRunLockStatus",
    "GenerationPageResult",
    "InvalidUploadError",
    "LocalDocumentStorage",
    "PDF_MAGIC_HEADER",
    "PNG_MAGIC_HEADER",
    "PermanentVerificationResult",
    "PreviewPageInspection",
    "PromotionResult",
    "PromotionStatus",
    "ResumableDirCursor",
    "ResumableGenerationCursor",
    "SentinelFileLock",
    "StagedPreviewResult",
    "StagedUploadMetadata",
    "StagingWriteResult",
    "StorageConfigurationError",
    "StorageError",
    "StorageIOError",
    "StoragePathError",
    "UploadLockError",
    "UploadSizeLimitError",
    "UploadStagingSession",
    "acquire_job_sentinel_lock",
    "build_minimal_valid_png_bytes",
    "create_document_storage",
    "try_acquire_job_sentinel_lock",
    "validate_png_file",
]
