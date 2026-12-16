"""Domain and service-layer exceptions for upload lifecycle, programs, and applicability."""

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


class InstitutionNotFoundError(EntityNotFoundError):
    """Raised when a target Institution does not exist."""

    def __init__(self, message: str = "Institution was not found.") -> None:
        super().__init__(message, error_code="INSTITUTION_NOT_FOUND")


class InstitutionInactiveError(ServiceError):
    """Raised when an operation targets an inactive Institution."""

    def __init__(self, message: str = "Institution is inactive.") -> None:
        super().__init__(message, error_code="INSTITUTION_INACTIVE")


class ProgramNotFoundError(EntityNotFoundError):
    """Raised when a target StudyProgram does not exist."""

    def __init__(self, message: str = "Study program was not found.") -> None:
        super().__init__(message, error_code="PROGRAM_NOT_FOUND")


class ProgramInactiveError(ServiceError):
    """Raised when an operation targets an inactive StudyProgram."""

    def __init__(self, message: str = "Study program is inactive.") -> None:
        super().__init__(message, error_code="PROGRAM_INACTIVE")


class RegulationNotFoundError(EntityNotFoundError):
    """Raised when a target Regulation does not exist."""

    def __init__(self, message: str = "Regulation was not found.") -> None:
        super().__init__(message, error_code="REGULATION_NOT_FOUND")


class ApplicabilityNotFoundError(EntityNotFoundError):
    """Raised when an explicit program-regulation applicability link does not exist."""

    def __init__(
        self, message: str = "Program regulation applicability link was not found."
    ) -> None:
        super().__init__(message, error_code="APPLICABILITY_NOT_FOUND")


class InstitutionScopeMismatchError(ServiceError):
    """Raised when linked entities belong to different institutions."""

    def __init__(
        self,
        message: str = "Regulation and study program must belong to the same institution.",
    ) -> None:
        super().__init__(message, error_code="INSTITUTION_MISMATCH")


class DuplicateProgramCodeError(ServiceError):
    """Raised when a program_code already exists within the same institution."""

    def __init__(
        self,
        message: str = "Study program code already exists in this institution.",
    ) -> None:
        super().__init__(message, error_code="DUPLICATE_PROGRAM_CODE")


class DuplicateApplicabilityError(ServiceError):
    """Raised when creating an applicability link collides with an existing link."""

    def __init__(
        self,
        message: str = "Regulation is already linked to this study program.",
        *,
        error_code: str = "DUPLICATE_APPLICABILITY",
    ) -> None:
        super().__init__(message, error_code=error_code)


class ApplicabilityConflictError(DuplicateApplicabilityError):
    """Raised when an applicability link already exists with conflicting attributes."""

    def __init__(
        self,
        message: str = (
            "Regulation is already linked to this study program with different attributes."
        ),
    ) -> None:
        super().__init__(message, error_code="APPLICABILITY_CONFLICT")


class InvalidApplicabilityCardinalityError(ServiceError):
    """Raised when an applicability operation violates scope cardinality rules."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_APPLICABILITY_CARDINALITY",
    ) -> None:
        super().__init__(message, error_code=error_code)


class PublishedRegulationCardinalityError(InvalidApplicabilityCardinalityError):
    """Raised when detaching a link would violate published regulation cardinality."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="PUBLISHED_REGULATION_CARDINALITY_LOCKED")


class ProgramValidationError(ServiceError):
    """Raised when study-program or applicability inputs fail domain validation."""

    def __init__(self, message: str, *, error_code: str = "INVALID_PROGRAM_INPUT") -> None:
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


class AuditLoggingError(ServiceError):
    """Raised when security audit entry validation or persistence fails."""

    def __init__(
        self,
        message: str = "Security audit log operation failed.",
        *,
        error_code: str = "AUDIT_LOGGING_ERROR",
    ) -> None:
        super().__init__(message, error_code=error_code)


class MembershipValidationError(ServiceError):
    """Raised when membership administration inputs violate domain rules."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "MEMBERSHIP_VALIDATION_ERROR",
    ) -> None:
        super().__init__(message, error_code=error_code)


class MembershipNotFoundError(EntityNotFoundError):
    """Raised when a target user, study program, or membership does not exist."""

    def __init__(
        self,
        message: str = "Program membership was not found.",
        *,
        error_code: str = "MEMBERSHIP_NOT_FOUND",
    ) -> None:
        super().__init__(message, error_code=error_code)


class DuplicateMembershipError(ServiceError):
    """Raised when creating a duplicate `(user_id, study_program_id)` membership."""

    def __init__(
        self,
        message: str = "User already has a membership for this study program.",
        *,
        error_code: str = "DUPLICATE_MEMBERSHIP",
    ) -> None:
        super().__init__(message, error_code=error_code)


class InvalidMembershipTransitionError(InvalidStateTransitionError):
    """Raised when a membership lifecycle state transition is invalid."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_MEMBERSHIP_TRANSITION",
    ) -> None:
        super().__init__(message, error_code=error_code)
