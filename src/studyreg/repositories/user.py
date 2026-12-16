"""Repository for User identity lookup and atomic first-login provisioning."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import User
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)


def _normalize_identity_part(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")
    cleaned = value.strip()
    if len(cleaned) > 512:
        raise ValueError(f"{field_name} must not exceed 512 characters.")
    return cleaned


class UserRepository:
    """Parameterized persistence operations for `studyreg.users`."""

    def get_by_id(
        self,
        session: Session,
        user_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> User | None:
        """Fetch a User by primary key, or None."""
        stmt = select(User).where(User.id == user_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        user_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> User:
        """Fetch a User by primary key or raise RecordNotFoundError."""
        user = self.get_by_id(
            session,
            user_id,
            for_update=for_update,
            populate_existing=for_update,
        )
        if user is None:
            raise RecordNotFoundError(
                f"User {user_id} was not found.",
                error_code="USER_NOT_FOUND",
            )
        return user

    def get_by_issuer_and_subject(
        self,
        session: Session,
        *,
        issuer: str,
        external_subject: str,
        populate_existing: bool = False,
    ) -> User | None:
        """Fetch a User by unique `(issuer, external_subject)`."""
        cleaned_issuer = _normalize_identity_part(issuer, field_name="issuer")
        cleaned_subject = _normalize_identity_part(
            external_subject,
            field_name="external_subject",
        )
        stmt = select(User).where(
            User.issuer == cleaned_issuer,
            User.external_subject == cleaned_subject,
        )
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def create(self, session: Session, user: User) -> User:
        """Persist a new User inside caller transaction (`flush()` only)."""
        try:
            session.add(user)
            session.flush()
            session.refresh(user)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="User creation")
        return user

    def get_or_create_by_identity(
        self,
        session: Session,
        *,
        issuer: str,
        external_subject: str,
    ) -> tuple[User, bool]:
        """Resolve `(issuer, external_subject)` or provision atomically as unprivileged user.

        Uses PostgreSQL `INSERT ... ON CONFLICT DO NOTHING RETURNING id` so concurrent
        first-login transactions never trigger unique constraint transaction aborts or require
        follow-up SQL after an `IntegrityError`.
        """
        cleaned_issuer = _normalize_identity_part(issuer, field_name="issuer")
        cleaned_subject = _normalize_identity_part(
            external_subject,
            field_name="external_subject",
        )

        existing = self.get_by_issuer_and_subject(
            session,
            issuer=cleaned_issuer,
            external_subject=cleaned_subject,
        )
        if existing is not None:
            return existing, False

        stmt = (
            pg_insert(User)
            .values(
                id=uuid.uuid4(),
                issuer=cleaned_issuer,
                external_subject=cleaned_subject,
                global_role=None,
                is_active=True,
            )
            .on_conflict_do_nothing(index_elements=["issuer", "external_subject"])
            .returning(User.id)
        )
        try:
            inserted_id = session.scalar(stmt)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="User provisioning")

        resolved = self.get_by_issuer_and_subject(
            session,
            issuer=cleaned_issuer,
            external_subject=cleaned_subject,
            populate_existing=True,
        )
        if resolved is None:
            raise RecordNotFoundError(
                "User identity disappeared after atomic provisioning.",
                error_code="USER_NOT_FOUND",
            )
        return resolved, inserted_id is not None
