"""Storage-specific exception hierarchy with sanitized public error messages."""

from __future__ import annotations

from studyreg.models.validators import sanitize_error_message


def _sanitize_storage_message(message: str, default: str = "Storage operation failed.") -> str:
    try:
        cleaned = sanitize_error_message(message, max_length=300)
        return cleaned if cleaned else default
    except Exception:
        return default


class StorageError(Exception):
    """Base exception raised by StudyReg AI storage operations."""

    def __init__(self, message: str, *, error_code: str = "STORAGE_ERROR") -> None:
        self.error_code = error_code
        super().__init__(_sanitize_storage_message(message))


class StorageConfigurationError(StorageError):
    """Raised when configured storage directories are invalid or unsafe."""

    def __init__(self, message: str, *, error_code: str = "STORAGE_CONFIGURATION_ERROR") -> None:
        super().__init__(message, error_code=error_code)


class StoragePathError(StorageError):
    """Raised on unsafe storage keys, traversal attempts, or symlink escapes."""

    def __init__(self, message: str, *, error_code: str = "STORAGE_PATH_ERROR") -> None:
        super().__init__(message, error_code=error_code)


class UploadLockError(StorageError):
    """Raised when exclusive upload ownership cannot be established or collides."""

    def __init__(self, message: str, *, error_code: str = "UPLOAD_LOCK_ERROR") -> None:
        super().__init__(message, error_code=error_code)


class UploadSizeLimitError(StorageError):
    """Raised when an upload stream exceeds the configured maximum byte limit."""

    def __init__(self, message: str, *, error_code: str = "UPLOAD_SIZE_LIMIT_EXCEEDED") -> None:
        super().__init__(message, error_code=error_code)


class InvalidUploadError(StorageError):
    """Raised when a staged payload fails structural header or state checks."""

    def __init__(self, message: str, *, error_code: str = "INVALID_UPLOAD") -> None:
        super().__init__(message, error_code=error_code)


class ChecksumMismatchError(StorageError):
    """Raised when a computed SHA-256 digest does not match expectations."""

    def __init__(self, message: str, *, error_code: str = "CHECKSUM_MISMATCH") -> None:
        super().__init__(message, error_code=error_code)


class StorageIOError(StorageError):
    """Raised when a low-level filesystem operation fails without exposing OS paths."""

    def __init__(self, message: str, *, error_code: str = "STORAGE_IO_ERROR") -> None:
        super().__init__(message, error_code=error_code)
