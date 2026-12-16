"""ORM model for current per-user, per-program authorization memberships."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import MembershipStatus, ProgramMembershipRole

if TYPE_CHECKING:
    from studyreg.models.study_program import StudyProgram
    from studyreg.models.user import User

_ALLOWED_ROLES = frozenset(role.value for role in ProgramMembershipRole)
_ALLOWED_STATUSES = frozenset(status.value for status in MembershipStatus)


class UserProgramMembership(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Current program membership state for a `(user_id, study_program_id)` pair."""

    __tablename__ = "user_program_memberships"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "study_program_id",
            name="uq_user_program_memberships_user_program",
        ),
        CheckConstraint(
            "role IN ('student', 'faculty', 'program_coordinator')",
            name="role_valid",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended', 'revoked')",
            name="status_valid",
        ),
        CheckConstraint(
            "expires_at IS NULL OR expires_at > granted_at",
            name="expires_after_granted",
        ),
        Index("ix_user_program_memberships_user_id", "user_id"),
        Index("ix_user_program_memberships_program_status", "study_program_id", "status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    study_program_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.study_programs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=MembershipStatus.ACTIVE.value,
        server_default=text("'active'"),
    )
    granted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.users.id", ondelete="SET NULL"),
        nullable=True,
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(
        "User",
        back_populates="memberships",
        foreign_keys="[UserProgramMembership.user_id]",
    )
    granted_by_user: Mapped[User | None] = relationship(
        "User",
        foreign_keys="[UserProgramMembership.granted_by_user_id]",
    )
    study_program: Mapped[StudyProgram] = relationship(
        "StudyProgram",
        back_populates="memberships",
    )

    @validates("role")
    def _validate_role(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or value.strip() not in _ALLOWED_ROLES:
            raise ValueError(f"Unsupported membership role: {value!r}.")
        return value.strip()

    @validates("status")
    def _validate_status(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or value.strip() not in _ALLOWED_STATUSES:
            raise ValueError(f"Unsupported membership status: {value!r}.")
        return value.strip()

    @validates("expires_at")
    def _validate_expires_at(self, _key: str, value: datetime | None) -> datetime | None:
        if value is not None and self.granted_at is not None and value <= self.granted_at:
            raise ValueError("expires_at must be strictly later than granted_at.")
        return value

    def __repr__(self) -> str:
        return (
            f"UserProgramMembership(id={self.id!r}, user_id={self.user_id!r}, "
            f"study_program_id={self.study_program_id!r}, role={self.role!r}, "
            f"status={self.status!r})"
        )
