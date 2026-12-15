"""Read-only lookup repository for RegulationVersion records."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.models import RegulationVersion
from studyreg.repositories.exceptions import RecordNotFoundError


class RegulationVersionRepository:
    """Parameterized read-only queries for RegulationVersion records."""

    def get_by_id(
        self,
        session: Session,
        regulation_version_id: uuid.UUID,
    ) -> RegulationVersion | None:
        """Return a RegulationVersion by primary key, or None if absent."""
        stmt = select(RegulationVersion).where(RegulationVersion.id == regulation_version_id)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        regulation_version_id: uuid.UUID,
    ) -> RegulationVersion:
        """Return a RegulationVersion by primary key or raise RecordNotFoundError."""
        version = self.get_by_id(session, regulation_version_id)
        if version is None:
            raise RecordNotFoundError(
                f"RegulationVersion {regulation_version_id} was not found.",
                error_code="REGULATION_VERSION_NOT_FOUND",
            )
        return version

    def get_by_regulation_and_label(
        self,
        session: Session,
        regulation_id: uuid.UUID,
        version_label: str,
    ) -> RegulationVersion | None:
        """Return a RegulationVersion matching `(regulation_id, version_label)`, or None."""
        stmt = select(RegulationVersion).where(
            RegulationVersion.regulation_id == regulation_id,
            RegulationVersion.version_label == version_label.strip(),
        )
        return session.scalar(stmt)

    def get_current_for_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> RegulationVersion | None:
        """Return the active (`is_current=True`) RegulationVersion for a regulation, if any."""
        stmt = select(RegulationVersion).where(
            RegulationVersion.regulation_id == regulation_id,
            RegulationVersion.is_current.is_(True),
        )
        return session.scalar(stmt)
