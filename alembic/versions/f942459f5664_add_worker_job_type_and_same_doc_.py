"""add_worker_job_type_and_same_doc_pointers

Revision ID: f942459f5664
Revises: 864b337b90e9
Create Date: 2026-12-15 23:32:48.611558

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f942459f5664'
down_revision: Union[str, Sequence[str], None] = '864b337b90e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema with job_type, active-job partial index, and same-doc pointers."""
    op.add_column(
        'ingestion_jobs',
        sa.Column(
            'job_type',
            sa.String(length=32),
            server_default=sa.text("'initial_ingestion'"),
            nullable=False,
        ),
        schema='studyreg',
    )
    op.create_check_constraint(
        op.f('ck_ingestion_jobs_job_type_valid'),
        'ingestion_jobs',
        "job_type IN ('initial_ingestion', 'reingestion', 'preview_repair')",
        schema='studyreg',
    )
    op.create_unique_constraint(
        'uq_ingestion_jobs_id_source_doc',
        'ingestion_jobs',
        ['id', 'source_document_id'],
        schema='studyreg',
    )
    op.create_index(
        'uq_ingestion_jobs_one_active_per_doc',
        'ingestion_jobs',
        ['source_document_id'],
        unique=True,
        schema='studyreg',
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )

    op.add_column(
        'source_documents',
        sa.Column('active_ingestion_job_id', sa.Uuid(), nullable=True),
        schema='studyreg',
    )
    op.add_column(
        'source_documents',
        sa.Column('last_committed_status', sa.String(length=16), nullable=True),
        schema='studyreg',
    )
    op.add_column(
        'source_documents',
        sa.Column('active_preview_generation', sa.String(length=64), nullable=True),
        schema='studyreg',
    )
    op.create_check_constraint(
        op.f('ck_source_documents_last_committed_status_valid'),
        'source_documents',
        "last_committed_status IS NULL OR last_committed_status IN ('completed', 'partial')",
        schema='studyreg',
    )
    op.create_check_constraint(
        op.f('ck_source_documents_active_preview_generation_safe'),
        'source_documents',
        "active_preview_generation IS NULL OR ("
        "char_length(btrim(active_preview_generation)) BETWEEN 1 AND 64 "
        "AND active_preview_generation = btrim(active_preview_generation) "
        "AND active_preview_generation NOT IN ('.', '..') "
        "AND active_preview_generation !~ '[\\\\/:[:space:][:cntrl:]]'"
        ")",
        schema='studyreg',
    )
    op.create_check_constraint(
        op.f('ck_source_documents_committed_pointers_all_or_none'),
        'source_documents',
        "(active_ingestion_job_id IS NULL AND last_committed_status IS NULL "
        "AND active_preview_generation IS NULL) OR "
        "(active_ingestion_job_id IS NOT NULL AND last_committed_status IS NOT NULL "
        "AND active_preview_generation IS NOT NULL)",
        schema='studyreg',
    )
    op.create_index(
        'ix_source_documents_active_ingestion_job_id',
        'source_documents',
        ['active_ingestion_job_id'],
        unique=False,
        schema='studyreg',
    )
    op.create_foreign_key(
        'fk_source_documents_active_job_same_doc',
        'source_documents',
        'ingestion_jobs',
        ['active_ingestion_job_id', 'id'],
        ['id', 'source_document_id'],
        source_schema='studyreg',
        referent_schema='studyreg',
        ondelete='RESTRICT',
    )


def downgrade() -> None:
    """Downgrade schema cleanly in reverse FK/constraint dependency order."""
    op.drop_constraint(
        'fk_source_documents_active_job_same_doc',
        'source_documents',
        schema='studyreg',
        type_='foreignkey',
    )
    op.drop_index(
        'ix_source_documents_active_ingestion_job_id',
        table_name='source_documents',
        schema='studyreg',
    )
    op.drop_constraint(
        op.f('ck_source_documents_committed_pointers_all_or_none'),
        'source_documents',
        schema='studyreg',
        type_='check',
    )
    op.drop_constraint(
        op.f('ck_source_documents_active_preview_generation_safe'),
        'source_documents',
        schema='studyreg',
        type_='check',
    )
    op.drop_constraint(
        op.f('ck_source_documents_last_committed_status_valid'),
        'source_documents',
        schema='studyreg',
        type_='check',
    )
    op.drop_column('source_documents', 'active_preview_generation', schema='studyreg')
    op.drop_column('source_documents', 'last_committed_status', schema='studyreg')
    op.drop_column('source_documents', 'active_ingestion_job_id', schema='studyreg')

    op.drop_index(
        'uq_ingestion_jobs_one_active_per_doc',
        table_name='ingestion_jobs',
        schema='studyreg',
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.drop_constraint(
        'uq_ingestion_jobs_id_source_doc',
        'ingestion_jobs',
        schema='studyreg',
        type_='unique',
    )
    op.drop_constraint(
        op.f('ck_ingestion_jobs_job_type_valid'),
        'ingestion_jobs',
        schema='studyreg',
        type_='check',
    )
    op.drop_column('ingestion_jobs', 'job_type', schema='studyreg')
