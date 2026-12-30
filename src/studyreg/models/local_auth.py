"""ORM models for opt-in local email/password credentials and revocable auth sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LocalCredential(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores scrypt-hashed local credentials linked 1:1 to a canonical `users` row."""

    __tablename__ = "local_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_local_credentials_user_id"),
        UniqueConstraint("email", name="uq_local_credentials_email"),
        CheckConstraint("char_length(btrim(email)) BETWEEN 3 AND 320", name="email_non_empty"),
        CheckConstraint(
            "char_length(btrim(full_name)) BETWEEN 1 AND 200",
            name="full_name_non_empty",
        ),
        CheckConstraint(
            "char_length(btrim(password_hash)) BETWEEN 16 AND 512",
            name="password_hash_non_empty",
        ),
        Index("ix_local_credentials_email", "email"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.users.id", ondelete="CASCADE"),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    terms_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class AuthSession(UUIDPrimaryKeyMixin, Base):
    """Revocable server-side session storing only SHA-256 hash of the cookie token."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        CheckConstraint("char_length(token_hash) = 64", name="token_hash_sha256_len"),
        CheckConstraint("char_length(csrf_token) >= 32", name="csrf_token_len"),
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    remember_me: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
