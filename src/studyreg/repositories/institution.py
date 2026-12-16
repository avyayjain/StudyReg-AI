"""Repository for Institution persistence, row locking, and corpus fingerprints."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.domain.fingerprints import validate_corpus_fingerprint
from studyreg.models import Institution
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)

MAX_INSTITUTION_LIST_LIMIT = 500


class InstitutionRepository:
    """Parameterized persistence operations for `studyreg.institutions`."""

    def create(self, session: Session, institution: Institution) -> Institution:
        """Persist an Institution inside the caller's transaction (`flush()` only)."""
        try:
            session.add(institution)
            session.flush()
            session.refresh(institution)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="Institution creation")
        return institution

    def get_by_id(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> Institution | None:
        """Fetch an Institution by primary key, optionally locking the row."""
        stmt = select(Institution).where(Institution.id == institution_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Institution:
        """Fetch an Institution by ID or raise RecordNotFoundError."""
        inst = self.get_by_id(
            session,
            institution_id,
            for_update=for_update,
            populate_existing=for_update,
        )
        if inst is None:
            raise RecordNotFoundError(
                f"Institution {institution_id} was not found.",
                error_code="INSTITUTION_NOT_FOUND",
            )
        return inst

    def get_by_name(self, session: Session, name: str) -> Institution | None:
        """Fetch an Institution by exact trimmed name, or None."""
        stmt = select(Institution).where(Institution.name == name.strip())
        return session.scalar(stmt)

    def list_institutions(
        self,
        session: Session,
        *,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Institution]:
        """List institutions deterministically ordered by `(name ASC, id ASC)`."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_INSTITUTION_LIST_LIMIT)
        ):
            raise ValueError(f"limit must be an integer in [1, {MAX_INSTITUTION_LIST_LIMIT}].")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer.")

        stmt = select(Institution)
        if active_only:
            stmt = stmt.where(Institution.is_active.is_(True))
        stmt = (
            stmt.order_by(Institution.name.asc(), Institution.id.asc()).limit(limit).offset(offset)
        )
        return list(session.scalars(stmt).all())

    def update_corpus_fingerprint(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        corpus_fingerprint: str,
    ) -> Institution:
        """Update `institutions.corpus_fingerprint` inside the caller's transaction."""
        validated = validate_corpus_fingerprint(corpus_fingerprint, label="corpus_fingerprint")
        stmt = (
            update(Institution)
            .where(Institution.id == institution_id)
            .values(corpus_fingerprint=validated, updated_at=func.now())
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(
                exc,
                context="Institution corpus fingerprint update",
            )
        if result.rowcount != 1:
            raise RecordNotFoundError(
                f"Institution {institution_id} was not found.",
                error_code="INSTITUTION_NOT_FOUND",
            )
        updated = self.get_by_id(session, institution_id, populate_existing=True)
        assert updated is not None
        return updated
