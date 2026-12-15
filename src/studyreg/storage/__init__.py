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
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    PDF_MAGIC_HEADER,
    PermanentVerificationResult,
    PromotionResult,
    PromotionStatus,
    StagedUploadMetadata,
    StagingWriteResult,
)

__all__ = [
    "ChecksumMismatchError",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "DocumentStorage",
    "InvalidUploadError",
    "LocalDocumentStorage",
    "PDF_MAGIC_HEADER",
    "PermanentVerificationResult",
    "PromotionResult",
    "PromotionStatus",
    "StagedUploadMetadata",
    "StagingWriteResult",
    "StorageConfigurationError",
    "StorageError",
    "StorageIOError",
    "StoragePathError",
    "UploadLockError",
    "UploadSizeLimitError",
    "UploadStagingSession",
    "create_document_storage",
]
