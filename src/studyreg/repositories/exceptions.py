"""Typed exceptions for database repositories without leaking raw DB parameters."""

from __future__ import annotations

from typing import NoReturn

from sqlalchemy.exc import IntegrityError

from studyreg.models.validators import sanitize_error_message


class RepositoryError(Exception):
    """Base exception raised by StudyReg AI persistence repositories."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "REPOSITORY_ERROR",
        constraint_name: str | None = None,
    ) -> None:
        self.error_code = error_code
        self.constraint_name = constraint_name
        cleaned = sanitize_error_message(message, max_length=300) or "Repository error."
        super().__init__(cleaned)


class RecordNotFoundError(RepositoryError):
    """Raised when an expected database record does not exist."""

    def __init__(self, message: str, *, error_code: str = "RECORD_NOT_FOUND") -> None:
        super().__init__(message, error_code=error_code)


class DuplicateRecordError(RepositoryError):
    """Raised when inserting or updating violates a unique constraint."""

    def __init__(
        self,
        message: str,
        *,
        constraint_name: str | None = None,
        error_code: str = "DUPLICATE_RECORD",
    ) -> None:
        super().__init__(message, error_code=error_code, constraint_name=constraint_name)


class ForeignKeyViolationError(RepositoryError):
    """Raised when a foreign key reference does not exist or is restricted."""

    def __init__(
        self,
        message: str,
        *,
        constraint_name: str | None = None,
        error_code: str = "FOREIGN_KEY_VIOLATION",
    ) -> None:
        super().__init__(message, error_code=error_code, constraint_name=constraint_name)


class ConstraintViolationError(RepositoryError):
    """Raised when a CHECK or NOT NULL database constraint is violated."""

    def __init__(
        self,
        message: str,
        *,
        constraint_name: str | None = None,
        error_code: str = "CONSTRAINT_VIOLATION",
    ) -> None:
        super().__init__(message, error_code=error_code, constraint_name=constraint_name)


def raise_translated_integrity_error(exc: IntegrityError, *, context: str) -> NoReturn:
    """Translate SQLAlchemy IntegrityError into a safe typed repository exception.

    Callers must treat the active SQLAlchemy transaction as aborted and roll back
    rather than issuing additional SQL on the failed session.
    """
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name: str | None = getattr(diag, "constraint_name", None)
    sqlstate: str | None = getattr(orig, "sqlstate", None)

    suffix = f" ({constraint_name})" if constraint_name else ""
    if sqlstate == "23505" or "unique" in str(orig).lower():
        raise DuplicateRecordError(
            f"Duplicate record detected during {context}{suffix}.",
            constraint_name=constraint_name,
        ) from None
    if sqlstate == "23503" or "foreign key" in str(orig).lower():
        raise ForeignKeyViolationError(
            f"Foreign key violation during {context}{suffix}.",
            constraint_name=constraint_name,
        ) from None
    raise ConstraintViolationError(
        f"Database constraint violation during {context}{suffix}.",
        constraint_name=constraint_name,
    ) from None
