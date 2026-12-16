"""Typed, sanitized authentication and authorization exception hierarchy."""

from __future__ import annotations

from studyreg.models.validators import sanitize_error_message


class SecurityError(Exception):
    """Base exception raised by StudyReg AI authentication and authorization boundaries."""

    def __init__(self, message: str, *, error_code: str = "SECURITY_ERROR") -> None:
        self.error_code = error_code
        cleaned = sanitize_error_message(message, max_length=300) or "Security check failed."
        super().__init__(cleaned)


class AuthenticationError(SecurityError):
    """Raised when credentials are missing, malformed, expired, invalid, or inactive."""

    def __init__(self, message: str, *, error_code: str = "INVALID_CREDENTIALS") -> None:
        super().__init__(message, error_code=error_code)


class InactiveUserError(AuthenticationError):
    """Raised when a verified external identity maps to a deactivated database User."""

    def __init__(
        self,
        message: str = "User account is inactive.",
        *,
        error_code: str = "INACTIVE_USER",
    ) -> None:
        super().__init__(message, error_code=error_code)


class AuthenticationUnavailableError(SecurityError):
    """Raised when authentication configuration or external IdP keys are unavailable."""

    def __init__(
        self,
        message: str = "Authentication provider is unavailable.",
        *,
        error_code: str = "AUTH_PROVIDER_UNAVAILABLE",
    ) -> None:
        super().__init__(message, error_code=error_code)


class AuthorizationError(SecurityError):
    """Raised when an authenticated principal lacks required role or scope permissions."""

    def __init__(self, message: str, *, error_code: str = "FORBIDDEN") -> None:
        super().__init__(message, error_code=error_code)


class PlatformAdminRequiredError(AuthorizationError):
    """Raised when an action requires Platform Administrator privileges."""

    def __init__(
        self,
        message: str = "Platform Administrator privileges are required.",
    ) -> None:
        super().__init__(message, error_code="PLATFORM_ADMIN_REQUIRED")


class ProgramAccessDeniedError(AuthorizationError):
    """Raised when a principal lacks access to the target StudyProgram."""

    def __init__(
        self,
        message: str = "Access to the requested study program is denied.",
    ) -> None:
        super().__init__(message, error_code="PROGRAM_ACCESS_DENIED")


class VisibilityDeniedError(AuthorizationError):
    """Raised when a principal lacks permission for a regulation visibility level."""

    def __init__(
        self,
        message: str = "Access to the requested regulation visibility level is denied.",
    ) -> None:
        super().__init__(message, error_code="VISIBILITY_DENIED")


class CoordinatorAuthorizationError(AuthorizationError):
    """Raised when Program Coordinator authorization is missing for target program(s)."""

    def __init__(
        self,
        message: str = "Program Coordinator authorization is required for this study program.",
        *,
        error_code: str = "COORDINATOR_ACCESS_DENIED",
    ) -> None:
        super().__init__(message, error_code=error_code)


class InstitutionWideForbiddenError(AuthorizationError):
    """Raised when a non-platform-admin attempts to modify an institution_wide regulation."""

    def __init__(
        self,
        message: str = "Only Platform Administrators may modify institution-wide regulations.",
    ) -> None:
        super().__init__(message, error_code="INSTITUTION_WIDE_FORBIDDEN")


class WorkerAuthorizationError(AuthorizationError):
    """Raised when a worker service identity attempts human actions or lacks worker scope."""

    def __init__(
        self,
        message: str = "Worker service authorization failed.",
        *,
        error_code: str = "WORKER_ACTION_FORBIDDEN",
    ) -> None:
        super().__init__(message, error_code=error_code)


class AnonymousAccessDeniedError(AuthorizationError):
    """Raised when an anonymous principal attempts a restricted operation."""

    def __init__(
        self,
        message: str = "Anonymous access is denied for this resource.",
    ) -> None:
        super().__init__(message, error_code="ANONYMOUS_ACCESS_DENIED")
