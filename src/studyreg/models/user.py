"""ORM model for authenticated platform users without PII profile bloat."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, Index, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import GlobalRole

if TYPE_CHECKING:
    from studyreg.models.user_program_membership import UserProgramMembership


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """External OIDC/OAuth2 identity mapped cleanly without email or display-name storage."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("issuer", "external_subject", name="uq_users_issuer_subject"),
        CheckConstraint("char_length(btrim(issuer)) BETWEEN 1 AND 512", name="issuer_non_empty"),
        CheckConstraint(
            "char_length(btrim(external_subject)) BETWEEN 1 AND 512",
            name="external_subject_non_empty",
        ),
        CheckConstraint(
            "global_role IS NULL OR global_role = 'platform_admin'",
            name="global_role_valid",
        ),
        Index("ix_users_global_role", "global_role"),
    )

    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(512), nullable=False)
    global_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    memberships: Mapped[list[UserProgramMembership]] = relationship(
        "UserProgramMembership",
        back_populates="user",
        foreign_keys="[UserProgramMembership.user_id]",
        passive_deletes=True,
    )

    @validates("issuer", "external_subject")
    def _validate_required_identity_fields(self, key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string.")
        cleaned = value.strip()
        if len(cleaned) > 512:
            raise ValueError(f"{key} must not exceed 512 characters.")
        return cleaned

    @validates("global_role")
    def _validate_global_role(self, _key: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or value.strip() != GlobalRole.PLATFORM_ADMIN.value:
            raise ValueError("global_role must be None or 'platform_admin'.")
        return GlobalRole.PLATFORM_ADMIN.value

    def __repr__(self) -> str:
        return (
            f"User(id={self.id!r}, issuer={self.issuer!r}, "
            f"global_role={self.global_role!r}, is_active={self.is_active!r})"
        )
