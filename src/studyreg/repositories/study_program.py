"""Repository for StudyProgram persistence, deterministic locking, and lookups."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.domain.fingerprints import validate_corpus_fingerprint
from studyreg.models import StudyProgram
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)

MAX_PROGRAM_LIST_LIMIT = 500
_UNSET = object()


class StudyProgramRepository:
    """Parameterized persistence operations for `studyreg.study_programs`."""

    def create(self, session: Session, program: StudyProgram) -> StudyProgram:
        """Persist a StudyProgram inside the caller's transaction (`flush()` only)."""
        try:
            session.add(program)
            session.flush()
            session.refresh(program)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="StudyProgram creation")
        return program

    def get_by_id(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> StudyProgram | None:
        """Fetch a StudyProgram by primary key, optionally locking the row."""
        stmt = select(StudyProgram).where(StudyProgram.id == study_program_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> StudyProgram:
        """Fetch a StudyProgram by ID or raise RecordNotFoundError."""
        program = self.get_by_id(
            session,
            study_program_id,
            for_update=for_update,
            populate_existing=for_update,
        )
        if program is None:
            raise RecordNotFoundError(
                f"StudyProgram {study_program_id} was not found.",
                error_code="STUDY_PROGRAM_NOT_FOUND",
            )
        return program

    def lock_by_ids(
        self,
        session: Session,
        study_program_ids: Sequence[uuid.UUID],
    ) -> list[StudyProgram]:
        """Acquire row locks on `study_programs` in deterministic ascending UUID order."""
        sorted_ids = sorted(set(study_program_ids), key=str)
        if not sorted_ids:
            return []
        stmt = (
            select(StudyProgram)
            .where(StudyProgram.id.in_(sorted_ids))
            .order_by(StudyProgram.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return list(session.scalars(stmt).all())

    def get_by_institution_and_code(
        self,
        session: Session,
        institution_id: uuid.UUID,
        program_code: str,
    ) -> StudyProgram | None:
        """Fetch a StudyProgram matching `(institution_id, program_code)` preserving case."""
        stmt = select(StudyProgram).where(
            StudyProgram.institution_id == institution_id,
            StudyProgram.program_code == program_code.strip(),
        )
        return session.scalar(stmt)

    def exists_in_institution(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        institution_id: uuid.UUID,
    ) -> bool:
        """Return True iff `study_program_id` exists and belongs to `institution_id`."""
        stmt = select(StudyProgram.id).where(
            StudyProgram.id == study_program_id,
            StudyProgram.institution_id == institution_id,
        )
        return session.scalar(stmt) is not None

    def list_by_institution(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        active_only: bool = True,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StudyProgram]:
        """Return programs for an institution ordered deterministically by `(program_code, id)`."""
        return self.list_programs(
            session,
            institution_id=institution_id,
            active_only=active_only,
            limit=limit,
            offset=offset,
        )

    def list_programs(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID | None = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StudyProgram]:
        """Paginated deterministic query for `study_programs` optionally scoped by institution."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_PROGRAM_LIST_LIMIT)
        ):
            raise ValueError(f"limit must be an integer in [1, {MAX_PROGRAM_LIST_LIMIT}].")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer.")

        stmt = select(StudyProgram)
        if institution_id is not None:
            stmt = stmt.where(StudyProgram.institution_id == institution_id)
        if active_only:
            stmt = stmt.where(StudyProgram.is_active.is_(True))
        stmt = (
            stmt.order_by(StudyProgram.program_code.asc(), StudyProgram.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(session.scalars(stmt).all())

    def list_by_ids(
        self,
        session: Session,
        study_program_ids: Sequence[uuid.UUID],
        *,
        institution_id: uuid.UUID | None = None,
        active_only: bool = True,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StudyProgram]:
        """List programs matching `study_program_ids` deterministically with optional filters."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_PROGRAM_LIST_LIMIT)
        ):
            raise ValueError(f"limit must be an integer in [1, {MAX_PROGRAM_LIST_LIMIT}].")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer.")

        unique_ids = sorted(set(study_program_ids), key=str)
        if not unique_ids:
            return []

        stmt = select(StudyProgram).where(StudyProgram.id.in_(unique_ids))
        if institution_id is not None:
            stmt = stmt.where(StudyProgram.institution_id == institution_id)
        if active_only:
            stmt = stmt.where(StudyProgram.is_active.is_(True))
        stmt = (
            stmt.order_by(StudyProgram.program_code.asc(), StudyProgram.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(session.scalars(stmt).all())

    def update_corpus_fingerprint(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        corpus_fingerprint: str,
    ) -> StudyProgram:
        """Update `study_programs.corpus_fingerprint` inside the caller's transaction."""
        validated = validate_corpus_fingerprint(corpus_fingerprint, label="corpus_fingerprint")
        stmt = (
            update(StudyProgram)
            .where(StudyProgram.id == study_program_id)
            .values(corpus_fingerprint=validated, updated_at=func.now())
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(
                exc,
                context="StudyProgram corpus fingerprint update",
            )
        if result.rowcount != 1:
            raise RecordNotFoundError(
                f"StudyProgram {study_program_id} was not found.",
                error_code="STUDY_PROGRAM_NOT_FOUND",
            )
        updated = self.get_by_id(session, study_program_id, populate_existing=True)
        assert updated is not None
        return updated

    def update_fields(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        title: str | object = _UNSET,
        degree_type: str | object = _UNSET,
        faculty: str | None | object = _UNSET,
        default_language: str | object = _UNSET,
        is_active: bool | object = _UNSET,
    ) -> StudyProgram:
        """Update supported metadata and status fields on `StudyProgram` without committing."""
        values: dict[str, object] = {}
        if title is not _UNSET:
            values["title"] = title
        if degree_type is not _UNSET:
            values["degree_type"] = degree_type
        if faculty is not _UNSET:
            values["faculty"] = faculty
        if default_language is not _UNSET:
            values["default_language"] = default_language
        if is_active is not _UNSET:
            values["is_active"] = is_active

        if not values:
            return self.get_by_id_or_raise(session, study_program_id)

        values["updated_at"] = func.now()
        stmt = update(StudyProgram).where(StudyProgram.id == study_program_id).values(**values)
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="StudyProgram update")
        if result.rowcount != 1:
            raise RecordNotFoundError(
                f"StudyProgram {study_program_id} was not found.",
                error_code="STUDY_PROGRAM_NOT_FOUND",
            )
        updated = self.get_by_id(session, study_program_id, populate_existing=True)
        assert updated is not None
        return updated
