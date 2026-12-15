"""enforce_schema_lifecycle_invariants

Revision ID: 864b337b90e9
Revises: 84a9e3cf0a71
Create Date: 2026-12-15 17:54:55.664471

"""

from typing import Sequence, Union

from alembic import op
from alembic.util import CommandError
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "864b337b90e9"
down_revision: Union[str, Sequence[str], None] = "84a9e3cf0a71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. Remove unbenchmarked HNSW index; keep Vector(384) column and cosine operator support.
    op.drop_index(
        op.f("ix_chunk_embeddings_embedding_hnsw_cosine"),
        table_name="chunk_embeddings",
        schema="studyreg",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": "16", "ef_construction": "64"},
        postgresql_using="hnsw",
    )

    # 2. Backfill regulation_id from version if needed, then enforce composite FK + CHECK.
    op.execute(
        """
        UPDATE studyreg.query_logs AS ql
        SET regulation_id = rv.regulation_id
        FROM studyreg.regulation_versions AS rv
        WHERE ql.regulation_version_id = rv.id
          AND ql.regulation_id IS NULL
        """
    )
    op.create_unique_constraint(
        "uq_regulation_versions_id_regulation_id",
        "regulation_versions",
        ["id", "regulation_id"],
        schema="studyreg",
    )
    op.create_foreign_key(
        "fk_query_logs_version_same_regulation",
        "query_logs",
        "regulation_versions",
        ["regulation_version_id", "regulation_id"],
        ["id", "regulation_id"],
        source_schema="studyreg",
        referent_schema="studyreg",
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_query_logs_version_requires_regulation"),
        "query_logs",
        "regulation_version_id IS NULL OR regulation_id IS NOT NULL",
        schema="studyreg",
    )

    # 3. Allow unleased terminal UploadIntent states and enforce worker/lease pairing + status rules.
    op.alter_column(
        "upload_intents",
        "lease_expires_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        nullable=True,
        schema="studyreg",
    )
    op.execute(
        """
        UPDATE studyreg.upload_intents
        SET worker_id = NULL, lease_expires_at = NULL
        WHERE status IN ('registered', 'cleaned', 'failed')
          AND (worker_id IS NOT NULL OR lease_expires_at IS NOT NULL)
        """
    )
    op.create_check_constraint(
        op.f("ck_upload_intents_worker_lease_pairing"),
        "upload_intents",
        "(worker_id IS NULL AND lease_expires_at IS NULL) "
        "OR (worker_id IS NOT NULL AND lease_expires_at IS NOT NULL)",
        schema="studyreg",
    )
    op.create_check_constraint(
        op.f("ck_upload_intents_status_lease_state"),
        "upload_intents",
        "(status IN ('promoting', 'cleanup_pending') "
        "AND worker_id IS NOT NULL AND lease_expires_at IS NOT NULL) "
        "OR (status IN ('registered', 'cleaned', 'failed') "
        "AND worker_id IS NULL AND lease_expires_at IS NULL)",
        schema="studyreg",
    )


def downgrade() -> None:
    """Downgrade schema."""
    if not op.get_context().as_sql:
        null_lease_count = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT COUNT(*) FROM studyreg.upload_intents WHERE lease_expires_at IS NULL"
                )
            )
            .scalar_one()
        )
        if null_lease_count > 0:
            raise CommandError(
                f"Cannot downgrade revision 864b337b90e9 to 84a9e3cf0a71: "
                f"{null_lease_count} row(s) in studyreg.upload_intents have "
                "lease_expires_at IS NULL. Handle or archive unleased terminal "
                "upload intents before restoring NOT NULL on lease_expires_at."
            )
    else:
        error_fmt = (
            "Cannot downgrade revision 864b337b90e9 to 84a9e3cf0a71: % row(s) in "
            "studyreg.upload_intents have lease_expires_at IS NULL. Handle or archive "
            "unleased terminal upload intents before restoring NOT NULL on lease_expires_at."
        )
        op.execute(
            "DO $studyreg_downgrade_guard$\n"
            "DECLARE\n"
            "    null_lease_count BIGINT;\n"
            "BEGIN\n"
            "    SELECT COUNT(*)\n"
            "    INTO null_lease_count\n"
            "    FROM studyreg.upload_intents\n"
            "    WHERE lease_expires_at IS NULL;\n"
            "\n"
            "    IF null_lease_count > 0 THEN\n"
            f"        RAISE EXCEPTION '{error_fmt}', null_lease_count;\n"
            "    END IF;\n"
            "END\n"
            "$studyreg_downgrade_guard$"
        )

    op.drop_constraint(
        op.f("ck_upload_intents_status_lease_state"),
        "upload_intents",
        schema="studyreg",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_upload_intents_worker_lease_pairing"),
        "upload_intents",
        schema="studyreg",
        type_="check",
    )
    op.alter_column(
        "upload_intents",
        "lease_expires_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        nullable=False,
        schema="studyreg",
    )
    op.drop_constraint(
        op.f("ck_query_logs_version_requires_regulation"),
        "query_logs",
        schema="studyreg",
        type_="check",
    )
    op.drop_constraint(
        "fk_query_logs_version_same_regulation",
        "query_logs",
        schema="studyreg",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_regulation_versions_id_regulation_id",
        "regulation_versions",
        schema="studyreg",
        type_="unique",
    )
    op.create_index(
        op.f("ix_chunk_embeddings_embedding_hnsw_cosine"),
        "chunk_embeddings",
        ["embedding"],
        unique=False,
        schema="studyreg",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": "16", "ef_construction": "64"},
        postgresql_using="hnsw",
    )
