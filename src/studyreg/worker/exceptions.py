"""Worker-layer exceptions and deterministic retry error classification."""

from __future__ import annotations

from studyreg.services.exceptions import ServiceError

PERMANENT_INGESTION_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CORRUPT_PDF",
        "INVALID_PDF_HEADER",
        "UNSUPPORTED_PDF",
        "SOURCE_PDF_MISSING",
        "SOURCE_PDF_CHECKSUM_MISMATCH",
        "INVALID_JOB_DOCUMENT_STATE",
        "DUPLICATE_CORPUS_CONFLICT",
        "PERMANENT_VALIDATION_ERROR",
        "INCOMPLETE_PAGE_COVERAGE",
        "STORAGE_PATH_ERROR",
        "INVALID_PNG_HEADER",
        "NON_RETRYABLE_ERROR",
    }
)


def is_retryable_error_code(error_code: str | None) -> bool:
    """Return True unless `error_code` belongs to the known permanent error set."""
    if error_code is None:
        return True
    normalized = error_code.strip().upper()
    if not normalized:
        return True
    return normalized not in PERMANENT_INGESTION_ERROR_CODES


class WorkerError(ServiceError):
    """Base exception raised by worker control, execution, retry, or reconciliation."""

    def __init__(self, message: str, *, error_code: str = "WORKER_ERROR") -> None:
        super().__init__(message, error_code=error_code)


class JobLockConflictError(WorkerError):
    """Raised when per-job sentinel lock acquisition is contended."""

    def __init__(self, message: str, *, error_code: str = "JOB_LOCK_CONFLICT") -> None:
        super().__init__(message, error_code=error_code)


class InvalidJobDocumentStateError(WorkerError):
    """Raised when a job's explicit `job_type` conflicts with SourceDocument state."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_JOB_DOCUMENT_STATE",
    ) -> None:
        super().__init__(message, error_code=error_code)


class ProcessorExecutionError(WorkerError):
    """Raised by document processors with explicit transient vs permanent error coding."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "PROCESSOR_EXECUTION_ERROR",
        retryable: bool = True,
    ) -> None:
        if not retryable and error_code == "PROCESSOR_EXECUTION_ERROR":
            error_code = "PERMANENT_VALIDATION_ERROR"
        self.retryable = retryable and is_retryable_error_code(error_code)
        super().__init__(message, error_code=error_code)


class RetryNotEligibleError(WorkerError):
    """Raised when a failed job is ineligible for automatic retry allocation."""

    def __init__(self, message: str, *, error_code: str = "RETRY_NOT_ELIGIBLE") -> None:
        super().__init__(message, error_code=error_code)


class MaxRetryAttemptsReachedError(RetryNotEligibleError):
    """Raised when a document has reached `INGESTION_MAX_ATTEMPTS`."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "MAX_RETRY_ATTEMPTS_REACHED",
    ) -> None:
        super().__init__(message, error_code=error_code)


class AmbiguousCommitOutcomeError(WorkerError):
    """Raised when a database commit outcome remains indeterminate after verification."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "AMBIGUOUS_COMMIT_OUTCOME",
    ) -> None:
        super().__init__(message, error_code=error_code)
