"""Read-only repository for active UserProgramMembership authorization lookups."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from studyreg.models import MembershipStatus, StudyProgram, UserProgramMembership


def _normalize_utc(now_utc: datetime | None) -> datetime:
    if now_utc is None:
        return datetime.now(UTC)
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware UTC datetime.")
    return now_utc.astimezone(UTC)


class UserProgramMembershipRepository:
    """Read-only parameterized queries for `studyreg.user_program_memberships`."""

    def get_membership(
        self,
        session: Session,
        *,
        user_id: uuid.UUID,
        study_program_id: uuid.UUID,
    ) -> UserProgramMembership | None:
        """Fetch a single `(user_id, study_program_id)` membership regardless of status."""
        stmt = select(UserProgramMembership).where(
            UserProgramMembership.user_id == user_id,
            UserProgramMembership.study_program_id == study_program_id,
        )
        return session.scalar(stmt)

    def get_active_for_user(
        self,
        session: Session,
        *,
        user_id: uuid.UUID,
        now_utc: datetime | None = None,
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
