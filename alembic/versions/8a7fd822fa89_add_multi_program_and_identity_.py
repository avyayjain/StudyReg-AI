"""add_multi_program_and_identity_foundation

Revision ID: 8a7fd822fa89
Revises: f942459f5664
Create Date: 2026-12-16 05:54:00.789185

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "8a7fd822fa89"
down_revision: str | Sequence[str] | None = "f942459f5664"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMPTY_SHA256_HEX = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def upgrade() -> None:
    """Upgrade schema with institutions, study programs, applicability, users, and audit logs."""
    # 1. Create institutions table.
    op.create_table(
        "institutions",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "corpus_fingerprint",
            sa.String(length=64),
            server_default=sa.text(f"'{EMPTY_SHA256_HEX}'"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 255",
            name=op.f("ck_institutions_name_non_empty"),
        ),
        sa.CheckConstraint(
            "corpus_fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_institutions_corpus_fingerprint_sha256_hex"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutions")),
        sa.UniqueConstraint("name", name="uq_institutions_name"),
        schema="studyreg",
    )

    # 2. Insert one institution per distinct existing regulations.institution value verbatim.
    op.execute(
        sa.text(
            f"""
            INSERT INTO studyreg.institutions (id, name, is_active, corpus_fingerprint)
            SELECT
                gen_random_uuid(),
                distinct_inst.institution,
                TRUE,
                '{EMPTY_SHA256_HEX}'
            FROM (
                SELECT DISTINCT institution
                FROM studyreg.regulations
                WHERE institution IS NOT NULL
            ) AS distinct_inst
            """
        )
    )

    # 3. Add nullable regulations.institution_id and backfill by exact string match.
    op.add_column(
        "regulations",
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        schema="studyreg",
    )
    op.execute(
        sa.text(
            """
            UPDATE studyreg.regulations AS r
            SET institution_id = i.id
            FROM studyreg.institutions AS i
            WHERE r.institution = i.name
              AND r.institution_id IS NULL
            """
        )
    )

    # 4. Verify every existing regulation row resolved a valid institution_id.
    if not op.get_context().as_sql:
        missing_count = (
            op.get_bind()
            .execute(
                sa.text("SELECT COUNT(*) FROM studyreg.regulations WHERE institution_id IS NULL")
            )
            .scalar_one()
        )
        if missing_count > 0:
            raise CommandError(
                f"Cannot upgrade to {revision}: {missing_count} row(s) in studyreg.regulations "
                "could not be mapped to studyreg.institutions."
            )
    else:
        err_msg = (
            f"Cannot upgrade to {revision}: % row(s) in studyreg.regulations could not be "
            "mapped to studyreg.institutions."
        )
        op.execute(
            "DO $studyreg_upgrade_verify$\n"
            "DECLARE\n"
            "    missing_count BIGINT;\n"
            "BEGIN\n"
            "    SELECT COUNT(*)\n"
            "    INTO missing_count\n"
            "    FROM studyreg.regulations\n"
            "    WHERE institution_id IS NULL;\n"
            "\n"
            "    IF missing_count > 0 THEN\n"
            f"        RAISE EXCEPTION '{err_msg}', missing_count;\n"
            "    END IF;\n"
            "END\n"
            "$studyreg_upgrade_verify$"
        )

    # 5. Enforce NOT NULL, FK, scope/visibility columns, candidate key, and drop legacy string.
    op.alter_column(
        "regulations",
        "institution_id",
        existing_type=sa.Uuid(),
        nullable=False,
        schema="studyreg",
    )
    op.create_foreign_key(
        op.f("fk_regulations_institution_id_institutions"),
        "regulations",
        "institutions",
        ["institution_id"],
        ["id"],
        source_schema="studyreg",
        referent_schema="studyreg",
        ondelete="RESTRICT",
    )
    op.add_column(
        "regulations",
        sa.Column(
            "applicability_scope",
            sa.String(length=32),
            server_default=sa.text("'program_specific'"),
            nullable=False,
        ),
        schema="studyreg",
    )
    op.add_column(
        "regulations",
        sa.Column(
            "visibility",
            sa.String(length=32),
            server_default=sa.text("'program_members'"),
            nullable=False,
        ),
        schema="studyreg",
    )
    op.create_check_constraint(
        op.f("ck_regulations_title_non_empty"),
        "regulations",
        "char_length(btrim(title)) BETWEEN 1 AND 500",
        schema="studyreg",
    )
    op.create_check_constraint(
        op.f("ck_regulations_applicability_scope_valid"),
        "regulations",
        "applicability_scope IN ('program_specific', 'shared', 'institution_wide')",
        schema="studyreg",
    )
    op.create_check_constraint(
        op.f("ck_regulations_visibility_valid"),
        "regulations",
        "visibility IN ('public', 'program_members', 'staff_only', 'admin_only')",
        schema="studyreg",
    )
    op.create_unique_constraint(
        "uq_regulations_id_inst_scope",
        "regulations",
        ["id", "institution_id", "applicability_scope"],
        schema="studyreg",
    )
    op.create_index(
        "ix_regulations_institution_id",
        "regulations",
        ["institution_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_regulations_institution_scope",
        "regulations",
        ["institution_id", "applicability_scope"],
        unique=False,
        schema="studyreg",
    )
    op.drop_index("ix_regulations_institution", table_name="regulations", schema="studyreg")
    op.drop_column("regulations", "institution", schema="studyreg")

    # 6. Create study_programs.
    op.create_table(
        "study_programs",
        sa.Column("institution_id", sa.Uuid(), nullable=False),
        sa.Column("program_code", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("degree_type", sa.String(length=64), nullable=False),
        sa.Column("faculty", sa.String(length=255), nullable=True),
        sa.Column(
            "default_language",
            sa.String(length=16),
            server_default=sa.text("'de'"),
            nullable=False,
        ),
        sa.Column(
            "corpus_fingerprint",
            sa.String(length=64),
            server_default=sa.text(f"'{EMPTY_SHA256_HEX}'"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(program_code)) BETWEEN 1 AND 100",
            name=op.f("ck_study_programs_program_code_non_empty"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(title)) BETWEEN 1 AND 500",
            name=op.f("ck_study_programs_title_non_empty"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(degree_type)) BETWEEN 1 AND 64",
            name=op.f("ck_study_programs_degree_type_non_empty"),
        ),
        sa.CheckConstraint(
            "faculty IS NULL OR char_length(btrim(faculty)) BETWEEN 1 AND 255",
            name=op.f("ck_study_programs_faculty_non_empty"),
        ),
        sa.CheckConstraint(
            "default_language IN ('de', 'en')",
            name=op.f("ck_study_programs_default_language_valid"),
        ),
        sa.CheckConstraint(
            "corpus_fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_study_programs_corpus_fingerprint_sha256_hex"),
        ),
        sa.ForeignKeyConstraint(
            ["institution_id"],
            ["studyreg.institutions.id"],
            name=op.f("fk_study_programs_institution_id_institutions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_study_programs")),
        sa.UniqueConstraint(
            "institution_id",
            "program_code",
            name="uq_study_programs_institution_code",
        ),
        sa.UniqueConstraint("id", "institution_id", name="uq_study_programs_id_institution"),
        schema="studyreg",
    )
    op.create_index(
        "ix_study_programs_institution_id",
        "study_programs",
        ["institution_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_study_programs_institution_active",
        "study_programs",
        ["institution_id", "is_active"],
        unique=False,
        schema="studyreg",
    )

    # 7. Create program_regulation_applicability with same-institution & scope FKs.
    op.create_table(
        "program_regulation_applicability",
        sa.Column("study_program_id", sa.Uuid(), nullable=False),
        sa.Column("regulation_id", sa.Uuid(), nullable=False),
        sa.Column("institution_id", sa.Uuid(), nullable=False),
        sa.Column("regulation_applicability_scope", sa.String(length=32), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "regulation_applicability_scope IN ('program_specific', 'shared')",
            name=op.f("ck_program_regulation_applicability_explicit_scope_allowed"),
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to > effective_from",
            name=op.f("ck_program_regulation_applicability_valid_effective_dates"),
        ),
        sa.ForeignKeyConstraint(
            ["institution_id"],
            ["studyreg.institutions.id"],
            name="fk_pra_institution_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["study_program_id", "institution_id"],
            ["studyreg.study_programs.id", "studyreg.study_programs.institution_id"],
            name="fk_pra_program_same_institution",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["regulation_id", "institution_id", "regulation_applicability_scope"],
            [
                "studyreg.regulations.id",
                "studyreg.regulations.institution_id",
                "studyreg.regulations.applicability_scope",
            ],
            name="fk_pra_regulation_same_inst_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_regulation_applicability")),
        sa.UniqueConstraint(
            "study_program_id",
            "regulation_id",
            name="uq_pra_program_regulation",
        ),
        schema="studyreg",
    )
    op.create_index(
        "ix_pra_study_program_id",
        "program_regulation_applicability",
        ["study_program_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_pra_regulation_id",
        "program_regulation_applicability",
        ["regulation_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_pra_institution_id",
        "program_regulation_applicability",
        ["institution_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "uq_pra_single_program_specific",
        "program_regulation_applicability",
        ["regulation_id"],
        unique=True,
        schema="studyreg",
        postgresql_where=sa.text("regulation_applicability_scope = 'program_specific'"),
    )

    # 8. Create users.
    op.create_table(
        "users",
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("external_subject", sa.String(length=512), nullable=False),
        sa.Column("global_role", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(issuer)) BETWEEN 1 AND 512",
            name=op.f("ck_users_issuer_non_empty"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(external_subject)) BETWEEN 1 AND 512",
            name=op.f("ck_users_external_subject_non_empty"),
        ),
        sa.CheckConstraint(
            "global_role IS NULL OR global_role = 'platform_admin'",
            name=op.f("ck_users_global_role_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("issuer", "external_subject", name="uq_users_issuer_subject"),
        schema="studyreg",
    )
    op.create_index(
        "ix_users_global_role", "users", ["global_role"], unique=False, schema="studyreg"
    )

    # 9. Create user_program_memberships.
    op.create_table(
        "user_program_memberships",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("study_program_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('student', 'faculty', 'program_coordinator')",
            name=op.f("ck_user_program_memberships_role_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'revoked')",
            name=op.f("ck_user_program_memberships_status_valid"),
        ),
        sa.CheckConstraint(
            "expires_at IS NULL OR expires_at > granted_at",
            name=op.f("ck_user_program_memberships_expires_after_granted"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["studyreg.users.id"],
            name=op.f("fk_user_program_memberships_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["study_program_id"],
            ["studyreg.study_programs.id"],
            name=op.f("fk_user_program_memberships_study_program_id_study_programs"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["granted_by_user_id"],
            ["studyreg.users.id"],
            name=op.f("fk_user_program_memberships_granted_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_program_memberships")),
        sa.UniqueConstraint(
            "user_id",
            "study_program_id",
            name="uq_user_program_memberships_user_program",
        ),
        schema="studyreg",
    )
    op.create_index(
        "ix_user_program_memberships_user_id",
        "user_program_memberships",
        ["user_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_user_program_memberships_program_status",
        "user_program_memberships",
        ["study_program_id", "status"],
        unique=False,
        schema="studyreg",
    )

    # 10. Create security_audit_logs.
    op.create_table(
        "security_audit_logs",
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_identifier", sa.String(length=255), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("study_program_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('human_user', 'worker_service', 'reconciler_job', 'break_glass_token')",
            name=op.f("ck_security_audit_logs_actor_type_valid"),
        ),
        sa.CheckConstraint(
            "(actor_type = 'human_user' AND actor_user_id IS NOT NULL AND actor_identifier IS NULL) "
            "OR ("
            "actor_type IN ('worker_service', 'reconciler_job', 'break_glass_token') "
            "AND actor_user_id IS NULL "
            "AND actor_identifier IS NOT NULL "
            "AND char_length(btrim(actor_identifier)) > 0"
            ")",
            name=op.f("ck_security_audit_logs_actor_identity_consistent"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(action)) BETWEEN 1 AND 100",
            name=op.f("ck_security_audit_logs_action_non_empty"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(resource_type)) BETWEEN 1 AND 64",
            name=op.f("ck_security_audit_logs_resource_type_non_empty"),
        ),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'denied', 'failed')",
            name=op.f("ck_security_audit_logs_outcome_valid"),
        ),
        sa.CheckConstraint(
            "request_id IS NULL OR char_length(btrim(request_id)) BETWEEN 1 AND 128",
            name=op.f("ck_security_audit_logs_request_id_non_empty"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(metadata) = 'object'",
            name=op.f("ck_security_audit_logs_metadata_is_object"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["studyreg.users.id"],
            name=op.f("fk_security_audit_logs_actor_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["institution_id"],
            ["studyreg.institutions.id"],
            name=op.f("fk_security_audit_logs_institution_id_institutions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["study_program_id"],
            ["studyreg.study_programs.id"],
            name=op.f("fk_security_audit_logs_study_program_id_study_programs"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_audit_logs")),
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_occurred_at",
        "security_audit_logs",
        ["occurred_at"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_actor_type_occurred",
        "security_audit_logs",
        ["actor_type", "occurred_at"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_actor_user_occurred",
        "security_audit_logs",
        ["actor_user_id", "occurred_at"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_action_occurred",
        "security_audit_logs",
        ["action", "occurred_at"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_institution_occurred",
        "security_audit_logs",
        ["institution_id", "occurred_at"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_security_audit_logs_program_occurred",
        "security_audit_logs",
        ["study_program_id", "occurred_at"],
        unique=False,
        schema="studyreg",
    )

    # 11. Extend query_logs with nullable study_program_id FK preserving historical records.
    op.add_column(
        "query_logs",
        sa.Column("study_program_id", sa.Uuid(), nullable=True),
        schema="studyreg",
    )
    op.create_foreign_key(
        op.f("fk_query_logs_study_program_id_study_programs"),
        "query_logs",
        "study_programs",
        ["study_program_id"],
        ["id"],
        source_schema="studyreg",
        referent_schema="studyreg",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_query_logs_study_program_created",
        "query_logs",
        ["study_program_id", "created_at"],
        unique=False,
        schema="studyreg",
    )


def downgrade() -> None:
    """Downgrade schema, restoring legacy regulations.institution before removing new tables."""
    # 1. Remove query_logs.study_program_id relationship.
    op.drop_index(
        "ix_query_logs_study_program_created",
        table_name="query_logs",
        schema="studyreg",
    )
    op.drop_constraint(
        op.f("fk_query_logs_study_program_id_study_programs"),
        "query_logs",
        schema="studyreg",
        type_="foreignkey",
    )
    op.drop_column("query_logs", "study_program_id", schema="studyreg")

    # 2. Drop security_audit_logs.
    op.drop_index(
        "ix_security_audit_logs_program_occurred",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_security_audit_logs_institution_occurred",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_security_audit_logs_action_occurred",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_security_audit_logs_actor_user_occurred",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_security_audit_logs_actor_type_occurred",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_security_audit_logs_occurred_at",
        table_name="security_audit_logs",
        schema="studyreg",
    )
    op.drop_table("security_audit_logs", schema="studyreg")

    # 3. Drop user_program_memberships and users.
    op.drop_index(
        "ix_user_program_memberships_program_status",
        table_name="user_program_memberships",
        schema="studyreg",
    )
    op.drop_index(
        "ix_user_program_memberships_user_id",
        table_name="user_program_memberships",
        schema="studyreg",
    )
    op.drop_table("user_program_memberships", schema="studyreg")

    op.drop_index("ix_users_global_role", table_name="users", schema="studyreg")
    op.drop_table("users", schema="studyreg")

    # 4. Drop program_regulation_applicability and study_programs.
    op.drop_index(
        "uq_pra_single_program_specific",
        table_name="program_regulation_applicability",
        schema="studyreg",
        postgresql_where=sa.text("regulation_applicability_scope = 'program_specific'"),
    )
    op.drop_index(
        "ix_pra_institution_id",
        table_name="program_regulation_applicability",
        schema="studyreg",
    )
    op.drop_index(
        "ix_pra_regulation_id",
        table_name="program_regulation_applicability",
        schema="studyreg",
    )
    op.drop_index(
        "ix_pra_study_program_id",
        table_name="program_regulation_applicability",
        schema="studyreg",
    )
    op.drop_table("program_regulation_applicability", schema="studyreg")

    op.drop_index(
        "ix_study_programs_institution_active",
        table_name="study_programs",
        schema="studyreg",
    )
    op.drop_index(
        "ix_study_programs_institution_id",
        table_name="study_programs",
        schema="studyreg",
    )
    op.drop_table("study_programs", schema="studyreg")

    # 5. Reconstruct legacy regulations.institution from institutions.name before dropping FKs.
    op.add_column(
        "regulations",
        sa.Column("institution", sa.String(length=255), nullable=True),
        schema="studyreg",
    )
    op.execute(
        sa.text(
            """
            UPDATE studyreg.regulations AS r
            SET institution = i.name
            FROM studyreg.institutions AS i
            WHERE r.institution_id = i.id
              AND r.institution IS NULL
            """
        )
    )

    if not op.get_context().as_sql:
        missing_count = (
            op.get_bind()
            .execute(sa.text("SELECT COUNT(*) FROM studyreg.regulations WHERE institution IS NULL"))
            .scalar_one()
        )
        if missing_count > 0:
            raise CommandError(
                f"Cannot downgrade revision {revision} to {down_revision}: "
                f"{missing_count} row(s) in studyreg.regulations could not restore "
                "legacy institution name."
            )
    else:
        err_msg = (
            f"Cannot downgrade revision {revision} to {down_revision}: % row(s) in "
            "studyreg.regulations could not restore legacy institution name."
        )
        op.execute(
            "DO $studyreg_downgrade_verify$\n"
            "DECLARE\n"
            "    missing_count BIGINT;\n"
            "BEGIN\n"
            "    SELECT COUNT(*)\n"
            "    INTO missing_count\n"
            "    FROM studyreg.regulations\n"
            "    WHERE institution IS NULL;\n"
            "\n"
            "    IF missing_count > 0 THEN\n"
            f"        RAISE EXCEPTION '{err_msg}', missing_count;\n"
            "    END IF;\n"
            "END\n"
            "$studyreg_downgrade_verify$"
        )

    op.alter_column(
        "regulations",
        "institution",
        existing_type=sa.String(length=255),
        nullable=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_regulations_institution",
        "regulations",
        ["institution"],
        unique=False,
        schema="studyreg",
    )

    # 6. Drop new regulations columns/constraints and institutions table.
    op.drop_index(
        "ix_regulations_institution_scope",
        table_name="regulations",
        schema="studyreg",
    )
    op.drop_index(
        "ix_regulations_institution_id",
        table_name="regulations",
        schema="studyreg",
    )
    op.drop_constraint(
        "uq_regulations_id_inst_scope",
        "regulations",
        schema="studyreg",
        type_="unique",
    )
    op.drop_constraint(
        op.f("fk_regulations_institution_id_institutions"),
        "regulations",
        schema="studyreg",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_regulations_visibility_valid"),
        "regulations",
        schema="studyreg",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_regulations_applicability_scope_valid"),
        "regulations",
        schema="studyreg",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_regulations_title_non_empty"),
        "regulations",
        schema="studyreg",
        type_="check",
    )
    op.drop_column("regulations", "visibility", schema="studyreg")
    op.drop_column("regulations", "applicability_scope", schema="studyreg")
    op.drop_column("regulations", "institution_id", schema="studyreg")

    op.drop_table("institutions", schema="studyreg")
