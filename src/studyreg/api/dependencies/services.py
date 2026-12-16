"""Shared FastAPI service dependencies, request helpers, and error mappers."""

from __future__ import annotations

from fastapi import Request, status
from fastapi.responses import JSONResponse

from studyreg.models.validators import sanitize_error_message
from studyreg.repositories import InstitutionRepository, StudyProgramRepository
from studyreg.security import AuthorizationError, scrub_pii
from studyreg.services import (
    AuditLoggingError,
    DuplicateApplicabilityError,
    DuplicateMembershipError,
    DuplicateProgramCodeError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InstitutionInactiveError,
    InvalidApplicabilityCardinalityError,
    InvalidMembershipTransitionError,
    InvalidStateTransitionError,
    MembershipAdministrationService,
    MembershipValidationError,
    ProgramAdminService,
    ProgramInactiveError,
    ProgramValidationError,
    SecurityAuditService,
    ServiceError,
)

MAX_REQUEST_ID_HEADER_LEN = 128


def get_institution_repository() -> InstitutionRepository:
    """Return stateless InstitutionRepository."""
    return InstitutionRepository()


def get_study_program_repository() -> StudyProgramRepository:
    """Return stateless StudyProgramRepository."""
    return StudyProgramRepository()


def get_program_admin_service() -> ProgramAdminService:
    """Return stateless ProgramAdminService."""
    return ProgramAdminService()


def get_security_audit_service() -> SecurityAuditService:
    """Return stateless SecurityAuditService."""
    return SecurityAuditService()


def get_membership_admin_service() -> MembershipAdministrationService:
    """Return stateless MembershipAdministrationService."""
    return MembershipAdministrationService()


def extract_request_id(request: Request) -> str | None:
    """Extract and sanitize an optional X-Request-Id header for audit correlation."""
    raw_value = request.headers.get("x-request-id")
    if not isinstance(raw_value, str):
        return None
    stripped = raw_value.strip()
    if not stripped or len(stripped) > MAX_REQUEST_ID_HEADER_LEN:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        return None
    cleaned = scrub_pii(stripped)
    return cleaned or None


def map_service_error_to_response(exc: ServiceError) -> JSONResponse:
    """Translate domain/service exceptions into sanitized HTTP JSON errors."""
    safe_detail = sanitize_error_message(str(exc), max_length=240) or "Request failed."

    if isinstance(exc, EntityNotFoundError):
        status_code = status.HTTP_404_NOT_FOUND
    elif isinstance(
        exc,
        (
            DuplicateMembershipError,
            DuplicateProgramCodeError,
            DuplicateApplicabilityError,
            DuplicateRegistrationError,
            InstitutionInactiveError,
            ProgramInactiveError,
            InvalidMembershipTransitionError,
            InvalidStateTransitionError,
        ),
    ):
        status_code = status.HTTP_409_CONFLICT
    elif isinstance(
        exc,
        (
            MembershipValidationError,
            ProgramValidationError,
            InvalidApplicabilityCardinalityError,
        ),
    ):
        status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif isinstance(exc, AuditLoggingError):
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        safe_detail = "Security audit persistence failed."
    else:
        status_code = status.HTTP_400_BAD_REQUEST

    return JSONResponse(
        status_code=status_code,
        content={"detail": safe_detail, "error_code": exc.error_code},
    )


def map_authorization_error_to_response(exc: AuthorizationError) -> JSONResponse:
    """Translate Security AuthorizationError into a sanitized 403 JSON response."""
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": "Forbidden.", "error_code": exc.error_code},
    )
