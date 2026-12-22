"""add_regulation_cross_references

Revision ID: 2b01a1b2c3d4
Revises: 1055a820011e
Create Date: 2026-12-22 05:50:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "2b01a1b2c3d4"
down_revision: str | Sequence[str] | None = "1055a820011e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create studyreg.regulation_cross_references table with constraints and indexes."""
    op.create_table(
        "regulation_cross_references",
        sa.Column("institution_id", sa.Uuid(), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("source_regulation_id", sa.Uuid(), nullable=False),
        sa.Column("source_regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("source_page_number", sa.Integer(), nullable=False),
        sa.Column("source_section_id", sa.Uuid(), nullable=True),
        sa.Column("source_paragraph_id", sa.Uuid(), nullable=True),
        sa.Column("referenced_text", sa.String(length=500), nullable=False),
        sa.Column("normalized_ref_type", sa.String(length=64), nullable=False),
        sa.Column("normalized_identifier", sa.String(length=256), nullable=False),
        sa.Column("relationship_type", sa.String(length=64), nullable=False),
        sa.Column("extraction_method", sa.String(length=64), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("resolution_status", sa.String(length=32), nullable=False),
        sa.Column("review_status", sa.String(length=64), nullable=False),
        sa.Column("target_regulation_id", sa.Uuid(), nullable=True),
        sa.Column("target_regulation_version_id", sa.Uuid(), nullable=True),
        sa.Column("target_section_id", sa.Uuid(), nullable=True),
        sa.Column("candidate_target_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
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
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_regulation_cross_references_confidence_range",
        ),
        sa.CheckConstraint(
            "relationship_type IN ('REFERENCES', 'AMENDS', 'SUPERSEDES', 'REPEALS', "
            "'TRANSITIONAL_RULE_FOR', 'IMPLEMENTS', 'SUPPLEMENTS')",
            name="ck_regulation_cross_references_relationship_type_valid",
        ),
        sa.CheckConstraint(
            "resolution_status IN ('resolved', 'unresolved', 'ambiguous')",
            name="ck_regulation_cross_references_resolution_status_valid",
        ),
        sa.CheckConstraint(
            "review_status IN ('detected', 'resolved', 'manually_reviewed', "
            "'confirmed_legal_relationship')",
            name="ck_regulation_cross_references_review_status_valid",
        ),
        sa.CheckConstraint(
            "source_page_number >= 1",
            name="ck_regulation_cross_references_source_page_positive",
        ),
        sa.ForeignKeyConstraint(
            ["institution_id"],
            ["studyreg.institutions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["studyreg.source_documents.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_paragraph_id"],
            ["studyreg.paragraphs.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_regulation_id"],
            ["studyreg.regulations.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_regulation_version_id"],
            ["studyreg.regulation_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_section_id"],
            ["studyreg.sections.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_regulation_id"],
            ["studyreg.regulations.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_regulation_version_id"],
            ["studyreg.regulation_versions.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_section_id"],
            ["studyreg.sections.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_regulation_version_id",
            "source_page_number",
            "normalized_identifier",
            "relationship_type",
            "referenced_text",
            name="uq_cross_ref_dedup",
        ),
        schema="studyreg",
    )
    op.create_index(
        "ix_cross_ref_institution_id",
        "regulation_cross_references",
        ["institution_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_cross_ref_resolution_status",
        "regulation_cross_references",
        ["institution_id", "resolution_status"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_cross_ref_source_version",
        "regulation_cross_references",
        ["source_regulation_version_id"],
        unique=False,
        schema="studyreg",
    )
    op.create_index(
        "ix_cross_ref_target_version",
        "regulation_cross_references",
        ["target_regulation_version_id"],
        unique=False,
        schema="studyreg",
    )


def downgrade() -> None:
    """Drop studyreg.regulation_cross_references indexes and table."""
    op.drop_index(
        "ix_cross_ref_target_version",
        table_name="regulation_cross_references",
        schema="studyreg",
    )
    op.drop_index(
        "ix_cross_ref_source_version",
        table_name="regulation_cross_references",
        schema="studyreg",
    )
    op.drop_index(
        "ix_cross_ref_resolution_status",
        table_name="regulation_cross_references",
        schema="studyreg",
    )
    op.drop_index(
        "ix_cross_ref_institution_id",
        table_name="regulation_cross_references",
        schema="studyreg",
    )
    op.drop_table("regulation_cross_references", schema="studyreg")
