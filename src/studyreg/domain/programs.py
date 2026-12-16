"""Pure-Python validation rules for StudyProgram attributes."""

from __future__ import annotations

from datetime import date, datetime

from studyreg.domain.exceptions import DomainValidationError

SUPPORTED_PROGRAM_LANGUAGES: frozenset[str] = frozenset({"de", "en"})
MAX_PROGRAM_CODE_LENGTH = 100
MAX_PROGRAM_TITLE_LENGTH = 500
MAX_DEGREE_TYPE_LENGTH = 64
MAX_FACULTY_LENGTH = 255


def validate_program_code(value: object) -> str:
    """Trim whitespace and enforce 1..100 char length without changing case or Unicode."""
    if not isinstance(value, str):
        raise DomainValidationError(
            "program_code must be a non-empty string.",
            error_code="INVALID_PROGRAM_CODE",
        )
    trimmed = value.strip()
    if not trimmed:
        raise DomainValidationError(
            "program_code must not be blank.",
            error_code="INVALID_PROGRAM_CODE",
        )
    if len(trimmed) > MAX_PROGRAM_CODE_LENGTH:
        raise DomainValidationError(
            f"program_code must not exceed {MAX_PROGRAM_CODE_LENGTH} characters.",
            error_code="INVALID_PROGRAM_CODE",
        )
    return trimmed


def validate_program_title(value: object) -> str:
    """Trim whitespace and enforce 1..500 character non-empty program title."""
    if not isinstance(value, str) or not value.strip():
        raise DomainValidationError(
            "title must be a non-empty string.",
            error_code="INVALID_PROGRAM_TITLE",
        )
    trimmed = value.strip()
    if len(trimmed) > MAX_PROGRAM_TITLE_LENGTH:
        raise DomainValidationError(
            f"title must not exceed {MAX_PROGRAM_TITLE_LENGTH} characters.",
            error_code="INVALID_PROGRAM_TITLE",
        )
    return trimmed


def validate_degree_type(value: object) -> str:
    """Trim whitespace and enforce 1..64 character non-empty degree type."""
    if not isinstance(value, str) or not value.strip():
        raise DomainValidationError(
            "degree_type must be a non-empty string.",
            error_code="INVALID_DEGREE_TYPE",
        )
    trimmed = value.strip()
    if len(trimmed) > MAX_DEGREE_TYPE_LENGTH:
        raise DomainValidationError(
            f"degree_type must not exceed {MAX_DEGREE_TYPE_LENGTH} characters.",
            error_code="INVALID_DEGREE_TYPE",
        )
    return trimmed


def validate_faculty(value: object | None) -> str | None:
    """Validate optional faculty name (None or 1..255 trimmed chars)."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DomainValidationError(
            "faculty must be None or a non-empty string.",
            error_code="INVALID_FACULTY",
        )
    trimmed = value.strip()
    if len(trimmed) > MAX_FACULTY_LENGTH:
        raise DomainValidationError(
            f"faculty must not exceed {MAX_FACULTY_LENGTH} characters.",
            error_code="INVALID_FACULTY",
        )
    return trimmed


def validate_program_language(value: object) -> str:
    """Normalize and validate supported default program language ('de' or 'en')."""
    if not isinstance(value, str):
        raise DomainValidationError(
            "default_language must be a string ('de' or 'en').",
            error_code="INVALID_PROGRAM_LANGUAGE",
        )
    normalized = value.strip().lower()
    if normalized not in SUPPORTED_PROGRAM_LANGUAGES:
        raise DomainValidationError(
            f"Unsupported default_language {value!r}; expected one of: de, en.",
            error_code="INVALID_PROGRAM_LANGUAGE",
        )
    return normalized


def validate_effective_date_window(
    effective_from: date | None,
    effective_to: date | None,
) -> tuple[date | None, date | None]:
    """Validate optional applicability date range (`effective_to > effective_from`)."""
    if effective_from is not None and (
        isinstance(effective_from, datetime) or not isinstance(effective_from, date)
    ):
        raise DomainValidationError(
            "effective_from must be a date or None.",
            error_code="INVALID_EFFECTIVE_DATES",
        )
    if effective_to is not None and (
        isinstance(effective_to, datetime) or not isinstance(effective_to, date)
    ):
        raise DomainValidationError(
            "effective_to must be a date or None.",
            error_code="INVALID_EFFECTIVE_DATES",
        )
    if effective_from is not None and effective_to is not None and effective_to <= effective_from:
        raise DomainValidationError(
            "effective_to must be strictly later than effective_from.",
            error_code="INVALID_EFFECTIVE_DATES",
        )
    return effective_from, effective_to


def is_effective_on(
    *,
    effective_from: date | None,
    effective_to: date | None,
    as_of_date: date,
) -> bool:
    """Evaluate inclusive `[effective_from, effective_to]` bounds for `as_of_date`."""
    if effective_from is not None and effective_from > as_of_date:
        return False
    if effective_to is not None and as_of_date > effective_to:
        return False
    return True
