"""Repository for Regulation lookup, row locking, and active-version checks."""

from __future__ import annotations

import uuid

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import Regulation, RegulationVersion
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)


class RegulationRepository:
    """Parameterized persistence operations for `studyreg.regulations`."""

    def create(self, session: Session, regulation: Regulation) -> Regulation:
        """Persist a Regulation inside the caller's transaction (`flush()` only)."""
        try:
            session.add(regulation)
            session.flush()
            session.refresh(regulation)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="Regulation creation")
        return regulation

    def get_by_id(
        self,
        session: Session,
        regulation_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> Regulation | None:
        """Fetch a Regulation by primary key, optionally locking the row."""
        stmt = select(Regulation).where(Regulation.id == regulation_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        regulation_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Regulation:
        """Fetch a Regulation by ID or raise RecordNotFoundError."""
        regulation = self.get_by_id(
            session,
            regulation_id,
            for_update=for_update,
            populate_existing=for_update,
        )
        if regulation is None:
            raise RecordNotFoundError(
                f"Regulation {regulation_id} was not found.",
                error_code="REGULATION_NOT_FOUND",
            )
        return regulation

    def has_current_version(self, session: Session, regulation_id: uuid.UUID) -> bool:
        """Return True iff `regulation_id` has a `RegulationVersion` with `is_current=True`."""
        stmt = select(
            exists().where(
                RegulationVersion.regulation_id == regulation_id,
                RegulationVersion.is_current.is_(True),
            )
        )
        return bool(session.scalar(stmt))
