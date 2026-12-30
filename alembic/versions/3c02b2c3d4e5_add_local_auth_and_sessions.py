"""add_local_auth_and_sessions

Revision ID: 3c02b2c3d4e5
Revises: 2b01a1b2c3d4
Create Date: 2026-12-30 04:07:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3c02b2c3d4e5"
down_revision: str | Sequence[str] | None = "2b01a1b2c3d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create studyreg.local_credentials and studyreg.auth_sessions tables."""
    op.create_table(
        "local_credentials",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("password_hash", sa.String(length=512), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(email)) BETWEEN 3 AND 320",
            name="ck_local_credentials_email_non_empty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(full_name)) BETWEEN 1 AND 200",
            name="ck_local_credentials_full_name_non_empty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(password_hash)) BETWEEN 16 AND 512",
            name="ck_local_credentials_password_hash_non_empty",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["studyreg.users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="uq_local_credentials_email"),
        sa.UniqueConstraint("user_id", name="uq_local_credentials_user_id"),
        schema="studyreg",
    )
    op.create_index(
        "ix_local_credentials_email",
        "local_credentials",
        ["email"],
        unique=False,
        schema="studyreg",
    )

    op.create_table(
        "auth_sessions",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_token", sa.String(length=64), nullable=False),
        sa.Column(
            "remember_me",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(token_hash) = 64",
            name="ck_auth_sessions_token_hash_sha256_len",
        ),
        sa.CheckConstraint(
            "char_length(csrf_token) >= 32",
            name="ck_auth_sessions_csrf_token_len",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["studyreg.users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        schema="studyreg",
    )
    op.create_index(
        "ix_auth_sessions_user_id",
        "auth_sessions",
        ["user_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_auth_sessions_expires_at",
        "auth_sessions",
        ["expires_at"],
        unique=False,
        schema="studyreg",
    )


def downgrade() -> None:
    """Drop studyreg.auth_sessions and studyreg.local_credentials."""
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions", schema="studyreg")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions", schema="studyreg")
    op.drop_table("auth_sessions", schema="studyreg")
    op.drop_index(
        "ix_local_credentials_email",
        table_name="local_credentials",
        schema="studyreg",
    )
    op.drop_table("local_credentials", schema="studyreg")
