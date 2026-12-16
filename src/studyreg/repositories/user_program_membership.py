"""Read-only repository for active UserProgramMembership authorization lookups."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import MembershipStatus, StudyProgram, UserProgramMembership
from studyreg.repositories.exceptions import raise_translated_integrity_error


def _normalize_utc(now_utc: datetime | None) -> datetime:
    if now_utc is None:
        return datetime.now(UTC)
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware UTC datetime.")
    return now_utc.astimezone(UTC)


class UserProgramMembershipRepository:
    """Parameterized queries and persistence operations for `studyreg.user_program_memberships`."""

    def get_by_id(
        self,
        session: Session,
        membership_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> UserProgramMembership | None:
        """Fetch a membership by primary key, optionally locking the row."""
        stmt = select(UserProgramMembership).where(UserProgramMembership.id == membership_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_membership(
        self,
        session: Session,
        *,
        user_id: uuid.UUID,
        study_program_id: uuid.UUID,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> UserProgramMembership | None:
        """Fetch a single `(user_id, study_program_id)` membership regardless of status."""
        stmt = select(UserProgramMembership).where(
            UserProgramMembership.user_id == user_id,
            UserProgramMembership.study_program_id == study_program_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def list_for_user(
        self,
        session: Session,
        *,
        user_id: uuid.UUID,
    ) -> list[tuple[UserProgramMembership, StudyProgram]]:
        """List all memberships for `user_id` paired with their StudyProgram, deterministically."""
        stmt = (
            select(UserProgramMembership, StudyProgram)
            .join(StudyProgram, StudyProgram.id == UserProgramMembership.study_program_id)
            .where(UserProgramMembership.user_id == user_id)
            .order_by(StudyProgram.program_code.asc(), UserProgramMembership.id.asc())
        )
        return [(row[0], row[1]) for row in session.execute(stmt).all()]

    def create(
        self,
        session: Session,
        membership: UserProgramMembership,
    ) -> UserProgramMembership:
        """Persist a new UserProgramMembership inside caller transaction (`flush()` only)."""
        try:
            session.add(membership)
            session.flush()
            session.refresh(membership)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="UserProgramMembership creation")
        return membership

    def flush_changes(
        self,
        session: Session,
        membership: UserProgramMembership,
    ) -> UserProgramMembership:
        """Flush mutations on a managed UserProgramMembership inside caller transaction."""
        try:
            session.flush()
            session.refresh(membership)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="UserProgramMembership update")
        return membership

    def get_active_for_user(
        self,
        session: Session,
        *,
        user_id: uuid.UUID,
        now_utc: datetime | None = None,
        for_update: bool = False,
    ) -> list[tuple[UserProgramMembership, uuid.UUID]]:
        """Return active, unexpired `(membership, institution_id)` pairs for `user_id`."""
        check_time = _normalize_utc(now_utc)
        stmt = (
            select(UserProgramMembership, StudyProgram.institution_id)
            .join(StudyProgram, StudyProgram.id == UserProgramMembership.study_program_id)
            .where(
                UserProgramMembership.user_id == user_id,
                UserProgramMembership.status == MembershipStatus.ACTIVE.value,
                or_(
                    UserProgramMembership.expires_at.is_(None),
                    UserProgramMembership.expires_at > check_time,
                ),
            )
            .order_by(UserProgramMembership.study_program_id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update(of=UserProgramMembership).execution_options(
                populate_existing=True
            )
        return [(row[0], row[1]) for row in session.execute(stmt).all()]

    def list_active_for_program(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        now_utc: datetime | None = None,
    ) -> list[UserProgramMembership]:
        """Return active, unexpired memberships assigned to `study_program_id`."""
        check_time = _normalize_utc(now_utc)
        stmt = (
            select(UserProgramMembership)
            .where(
                UserProgramMembership.study_program_id == study_program_id,
                UserProgramMembership.status == MembershipStatus.ACTIVE.value,
                or_(
                    UserProgramMembership.expires_at.is_(None),
                    UserProgramMembership.expires_at > check_time,
                ),
            )
            .order_by(UserProgramMembership.user_id.asc())
        )
        return list(session.scalars(stmt).all())
