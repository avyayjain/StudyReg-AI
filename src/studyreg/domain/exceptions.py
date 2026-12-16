"""Framework-independent domain exception hierarchy for StudyReg AI."""

from __future__ import annotations

import uuid
from typing import Any


class DomainError(Exception):
    """Base domain rule violation carrying structured machine-readable context."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "DOMAIN_ERROR",
        context: dict[str, Any] | None = None,
    ) -> None:
        self.error_code = error_code
        self.context: dict[str, Any] = dict(context) if context is not None else {}
        super().__init__(message)


class DomainValidationError(DomainError):
    """Raised when domain invariants or value constraints are violated."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "DOMAIN_VALIDATION_ERROR",
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, error_code=error_code, context=context)


class InvalidApplicabilityScopeError(DomainValidationError):
    """Raised when an applicability_scope value is not one of the supported scopes."""

    def __init__(self, scope: object) -> None:
        self.scope = scope
        super().__init__(
            f"Invalid regulation applicability_scope: {scope!r}.",
            error_code="INVALID_APPLICABILITY_SCOPE",
            context={"scope": repr(scope)},
        )


class InvalidRegulationVisibilityError(DomainValidationError):
    """Raised when a regulation visibility value is unsupported."""

    def __init__(self, visibility: object) -> None:
        self.visibility = visibility
        super().__init__(
            f"Invalid regulation visibility: {visibility!r}.",
            error_code="INVALID_REGULATION_VISIBILITY",
            context={"visibility": repr(visibility)},
        )


class ApplicabilityCardinalityError(DomainValidationError):
    """Raised when linked study programs violate minimum or maximum scope cardinality."""

    def __init__(
        self,
        message: str,
        *,
        scope: str,
        link_count: int,
        is_published_or_active: bool,
        min_required: int | None = None,
        max_allowed: int | None = None,
        regulation_id: uuid.UUID | None = None,
    ) -> None:
        self.scope = scope
        self.link_count = link_count
        self.is_published_or_active = is_published_or_active
        self.min_required = min_required
        self.max_allowed = max_allowed
        self.regulation_id = regulation_id
        super().__init__(
            message,
            error_code="INVALID_APPLICABILITY_CARDINALITY",
            context={
                "scope": scope,
                "link_count": link_count,
                "is_published_or_active": is_published_or_active,
                "min_required": min_required,
                "max_allowed": max_allowed,
                "regulation_id": str(regulation_id) if regulation_id is not None else None,
            },
        )


class InstitutionMismatchError(DomainValidationError):
    """Raised when a regulation and linked program belong to different institutions."""

    def __init__(
        self,
        *,
        expected_institution_id: uuid.UUID,
        actual_institution_id: uuid.UUID,
        study_program_id: uuid.UUID | None = None,
        regulation_id: uuid.UUID | None = None,
    ) -> None:
        self.expected_institution_id = expected_institution_id
        self.actual_institution_id = actual_institution_id
        self.study_program_id = study_program_id
        self.regulation_id = regulation_id
        super().__init__(
            "Study program institution does not match parent regulation institution.",
            error_code="INSTITUTION_MISMATCH",
            context={
                "expected_institution_id": str(expected_institution_id),
                "actual_institution_id": str(actual_institution_id),
                "study_program_id": (
                    str(study_program_id) if study_program_id is not None else None
                ),
                "regulation_id": str(regulation_id) if regulation_id is not None else None,
            },
        )


class InvalidCorpusFingerprintError(DomainValidationError):
    """Raised when a corpus fingerprint is not a valid lowercase 64-char SHA-256 hex digest."""

    def __init__(self, *, label: str) -> None:
        self.label = label
        super().__init__(
            f"{label} must be a lowercase 64-character hexadecimal SHA-256 digest.",
            error_code="INVALID_CORPUS_FINGERPRINT",
            context={"label": label},
        )
