"""Domain and service-layer exceptions for upload lifecycle and registration."""

from __future__ import annotations

from studyreg.models.validators import sanitize_error_message


class ServiceError(Exception):
    """Base exception raised by StudyReg AI application services."""

    def __init__(self, message: str, *, error_code: str = "SERVICE_ERROR") -> None:
        self.error_code = error_code
        cleaned = sanitize_error_message(message, max_length=300) or "Service operation failed."
        super().__init__(cleaned)


class EntityNotFoundError(ServiceError):
    """Raised when a required domain entity does not exist."""

    def __init__(self, message: str, *, error_code: str = "ENTITY_NOT_FOUND") -> None:
        super().__init__(message, error_code=error_code)


class InvalidStateTransitionError(ServiceError):
    """Raised when a lifecycle state transition violates state-machine rules."""

    def __init__(self, message: str, *, error_code: str = "INVALID_STATE_TRANSITION") -> None:
        super().__init__(message, error_code=error_code)


class LeaseOwnershipError(ServiceError):
    """Raised when a worker lacks valid unexpired lease ownership."""

    def __init__(self, message: str, *, error_code: str = "LEASE_OWNERSHIP_ERROR") -> None:
        super().__init__(message, error_code=error_code)


class DuplicateRegistrationError(ServiceError):
    """Raised when document checksum, storage key, or intent registration collides."""

    def __init__(
        self,
        message: str,
        *,
        conflict_reason: str | None = None,
        constraint_name: str | None = None,
        error_code: str = "DUPLICATE_REGISTRATION",
    ) -> None:
        self.conflict_reason = conflict_reason
        self.constraint_name = constraint_name
        super().__init__(message, error_code=error_code)


class RegistrationIntegrityError(ServiceError):
    """Raised when upload registration inputs or database constraints conflict."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "REGISTRATION_INTEGRITY_ERROR",
    ) -> None:
        super().__init__(message, error_code=error_code)


class UploadOrchestrationError(ServiceError):
    """Raised when end-to-end upload orchestration fails after sanitization."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "UPLOAD_ORCHESTRATION_ERROR",
    ) -> None:
        super().__init__(message, error_code=error_code)


class AmbiguousRegistrationError(UploadOrchestrationError):
    """Raised when Transaction A commit outcome remains ambiguous after recovery."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "AMBIGUOUS_COMMIT_OUTCOME",
    ) -> None:
        super().__init__(message, error_code=error_code)
