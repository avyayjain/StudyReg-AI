"""Unit tests for Phase 0 Task 5C retrieval and ingestion ORM models."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from studyreg.db.base import DEFAULT_APPLICATION_SCHEMA, Base
from studyreg.models import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    Chunk,
    ChunkElement,
    ChunkElementType,
    ChunkEmbedding,
    DocumentPage,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    IngestionJobStatus,
    Paragraph,
    Section,
    Table,
)

pytestmark = pytest.mark.unit


def test_all_fifteen_tables_registered_and_fks_use_restrict() -> None:
    """All 15 models register under schema 'studyreg' with RESTRICT deletion across all FKs."""
    configure_mappers()

    expected = {
        f"{DEFAULT_APPLICATION_SCHEMA}.institutions",
        f"{DEFAULT_APPLICATION_SCHEMA}.study_programs",
        f"{DEFAULT_APPLICATION_SCHEMA}.regulations",
        f"{DEFAULT_APPLICATION_SCHEMA}.regulation_cross_references",
        f"{DEFAULT_APPLICATION_SCHEMA}.program_regulation_applicability",
        f"{DEFAULT_APPLICATION_SCHEMA}.regulation_versions",
        f"{DEFAULT_APPLICATION_SCHEMA}.source_documents",
        f"{DEFAULT_APPLICATION_SCHEMA}.document_pages",
        f"{DEFAULT_APPLICATION_SCHEMA}.sections",
        f"{DEFAULT_APPLICATION_SCHEMA}.paragraphs",
        f"{DEFAULT_APPLICATION_SCHEMA}.document_tables",
        f"{DEFAULT_APPLICATION_SCHEMA}.chunks",
        f"{DEFAULT_APPLICATION_SCHEMA}.chunk_elements",
        f"{DEFAULT_APPLICATION_SCHEMA}.chunk_embeddings",
        f"{DEFAULT_APPLICATION_SCHEMA}.ingestion_jobs",
        f"{DEFAULT_APPLICATION_SCHEMA}.ingestion_events",
        f"{DEFAULT_APPLICATION_SCHEMA}.upload_intents",
        f"{DEFAULT_APPLICATION_SCHEMA}.users",
        f"{DEFAULT_APPLICATION_SCHEMA}.local_credentials",
        f"{DEFAULT_APPLICATION_SCHEMA}.auth_sessions",
        f"{DEFAULT_APPLICATION_SCHEMA}.user_program_memberships",
        f"{DEFAULT_APPLICATION_SCHEMA}.security_audit_logs",
        f"{DEFAULT_APPLICATION_SCHEMA}.query_logs",
        f"{DEFAULT_APPLICATION_SCHEMA}.feedback",
    }
    assert set(Base.metadata.tables.keys()) == expected

    for table in Base.metadata.tables.values():
        assert table.schema == DEFAULT_APPLICATION_SCHEMA
        for fk in table.foreign_keys:
            if table.name == "user_program_memberships" and fk.parent.name == "granted_by_user_id":
                assert fk.ondelete == "SET NULL"
            elif table.name == "regulation_cross_references" and fk.parent.nullable:
                assert fk.ondelete == "SET NULL"
            elif (
                table.name in {"local_credentials", "auth_sessions"} and fk.parent.name == "user_id"
            ):
                assert fk.ondelete == "CASCADE"
            else:
                assert fk.ondelete == "RESTRICT"
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint) and constraint.name:
                assert not constraint.name.startswith(f"ck_{table.name}_ck_")


def test_chunk_page_range_validation_and_source_consistency() -> None:
    """Chunk validates 1-based page ranges, non-empty content, and same-document section FK."""
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()
    sec_a = Section(
        id=uuid.uuid4(),
        source_document_id=doc_a,
        heading="§ 5",
        section_path="§ 5",
        display_order=0,
    )
    sec_b = Section(
        id=uuid.uuid4(),
        source_document_id=doc_b,
        heading="§ 5 (Other)",
        section_path="§ 5 (Other)",
        display_order=0,
    )

    chunk = Chunk(
        id=uuid.uuid4(),
        source_document_id=doc_a,
        section=sec_a,
        content="[PO 2022 | § 5] Die Regelstudienzeit beträgt sechs Semester.",
        language="DE",
        chunk_index=0,
        page_start=4,
        page_end=5,
        token_count=12,
        chunk_metadata={"heading": "Regelstudienzeit"},
    )
    assert chunk.language == "de"
    assert isinstance(Chunk.__table__.c.metadata.type, JSONB)

    chunk_fks = {
        c.name: c for c in Chunk.__table__.constraints if isinstance(c, ForeignKeyConstraint)
    }
    assert "fk_chunks_section_same_doc" in chunk_fks
    assert chunk_fks["fk_chunks_section_same_doc"].ondelete == "RESTRICT"

    chunk_uqs = {c.name for c in Chunk.__table__.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_chunks_id_source_doc" in chunk_uqs
    assert "uq_chunks_doc_id_chunk_index" in chunk_uqs

    # Invalid page ranges (both orders)
    with pytest.raises(ValueError, match="page_start"):
        Chunk(
            source_document_id=doc_a,
            content="Valid",
            language="de",
            chunk_index=1,
            page_start=0,
            page_end=1,
        )
    with pytest.raises(ValueError, match="page_end"):
        Chunk(
            source_document_id=doc_a,
            content="Valid",
            language="de",
            chunk_index=1,
            page_start=5,
            page_end=3,
        )
    with pytest.raises(ValueError, match="page_end"):
        Chunk(
            source_document_id=doc_a,
            content="Valid",
            language="de",
            chunk_index=1,
            page_end=2,
            page_start=4,
        )

    # Empty content rejected
    with pytest.raises(ValueError, match="content"):
        Chunk(
            source_document_id=doc_a,
            content="   ",
            language="de",
            chunk_index=1,
            page_start=1,
            page_end=1,
        )

    # Cross-document section rejected
    with pytest.raises(ValueError, match="same source document"):
        Chunk(
            source_document_id=doc_a,
            section=sec_b,
            content="Mismatch",
            language="de",
            chunk_index=2,
            page_start=1,
            page_end=1,
        )


def test_chunk_element_mapping_exactly_one_source_and_cross_doc_guards() -> None:
    """ChunkElement enforces paragraph/table exclusivity, duplicate indexes, and same-doc FKs."""
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()

    page_a = DocumentPage(id=uuid.uuid4(), source_document_id=doc_a, page_number=1)
    page_b = DocumentPage(id=uuid.uuid4(), source_document_id=doc_b, page_number=1)

    para_a = Paragraph(
        id=uuid.uuid4(),
        document_page=page_a,
        display_order=0,
        text="Absatz 1",
    )
    table_a = Table(
        id=uuid.uuid4(),
        document_page=page_a,
        structured_data={"rows": [["ECTS", "30"]]},
        markdown_text="| ECTS | 30 |",
    )
    para_b = Paragraph(
        id=uuid.uuid4(),
        document_page=page_b,
        display_order=0,
        text="Other doc",
    )
    chunk_a = Chunk(
        id=uuid.uuid4(),
        source_document_id=doc_a,
        content="Absatz 1 + Tabelle",
        language="de",
        chunk_index=0,
        page_start=1,
        page_end=1,
    )

    elem_p = ChunkElement(
        id=uuid.uuid4(),
        chunk=chunk_a,
        element_type=ChunkElementType.PARAGRAPH,
        paragraph=para_a,
        element_order=0,
    )
    elem_t = ChunkElement(
        id=uuid.uuid4(),
        chunk=chunk_a,
        element_type=ChunkElementType.TABLE,
        table=table_a,
        element_order=1,
    )
    assert elem_p.source_document_id == doc_a
    assert elem_t.source_document_id == doc_a

    # Exactly-one-source violations
    with pytest.raises(ValueError, match="Paragraph mapping"):
        ChunkElement(
            chunk=chunk_a,
            element_type="paragraph",
            paragraph=para_a,
            table=table_a,
            element_order=0,
        )
    with pytest.raises(ValueError, match="Paragraph mapping"):
        ChunkElement(
            chunk=chunk_a,
            element_type="paragraph",
            element_order=0,
        )
    with pytest.raises(ValueError, match="Table mapping"):
        ChunkElement(
            chunk=chunk_a,
            element_type="table",
            paragraph=para_a,
            element_order=0,
        )

    # Cross-document mapping rejection in Python
    with pytest.raises(ValueError, match="same source document"):
        ChunkElement(
            chunk=chunk_a,
            element_type="paragraph",
            paragraph=para_b,
            element_order=2,
        )

    # Verify DB-level composite FKs, exclusivity check, and duplicate-prevention indexes
    ce_table = ChunkElement.__table__
    ce_checks = {c.name for c in ce_table.constraints if isinstance(c, CheckConstraint)}
    assert "ck_chunk_elements_exactly_one_source_element" in ce_checks

    ce_fks = {c.name: c for c in ce_table.constraints if isinstance(c, ForeignKeyConstraint)}
    for fk_name in (
        "fk_chunk_elements_chunk_same_doc",
        "fk_chunk_elements_paragraph_same_doc",
        "fk_chunk_elements_table_same_doc",
    ):
        assert fk_name in ce_fks
        assert ce_fks[fk_name].ondelete == "RESTRICT"

    idx_names = {idx.name: idx for idx in ce_table.indexes}
    assert idx_names["uq_chunk_elements_chunk_paragraph"].unique is True
    assert idx_names["uq_chunk_elements_chunk_table"].unique is True
    ce_uqs = {c.name for c in ce_table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_chunk_elements_chunk_order" in ce_uqs


def test_chunk_embedding_vector_dimensions_uniqueness_and_no_vector_index() -> None:
    """ChunkEmbedding uses Vector(384), rejects mismatched dims, and defers vector indexes."""
    vec_col_type = ChunkEmbedding.__table__.c.embedding.type
    assert isinstance(vec_col_type, Vector)
    assert vec_col_type.dim == DEFAULT_EMBEDDING_DIMENSIONS == 384

    emb = ChunkEmbedding(
        id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        model_name=DEFAULT_EMBEDDING_MODEL,
        dimensions=384,
        embedding=[0.01] * 384,
    )
    assert len(emb.embedding) == 384

    uqs = {c.name for c in ChunkEmbedding.__table__.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_chunk_embeddings_chunk_model" in uqs

    # Verify NO production vector index (hnsw/ivfflat) is attached before benchmark gate.
    for idx in ChunkEmbedding.__table__.indexes:
        assert "hnsw" not in idx.name.lower()
        assert "ivfflat" not in idx.name.lower()
        assert "postgresql_using" not in idx.dialect_options.get("postgresql", {})

    # Wrong dimensions or vector length rejected
    with pytest.raises(ValueError, match="dimensions=384"):
        ChunkEmbedding(
            chunk_id=uuid.uuid4(),
            model_name="other-model",
            dimensions=768,
            embedding=[0.0] * 384,
        )
    with pytest.raises(ValueError, match="length must equal 384"):
        ChunkEmbedding(
            chunk_id=uuid.uuid4(),
            model_name=DEFAULT_EMBEDDING_MODEL,
            dimensions=384,
            embedding=[0.0] * 128,
        )
    with pytest.raises(ValueError, match="finite"):
        ChunkEmbedding(
            chunk_id=uuid.uuid4(),
            model_name=DEFAULT_EMBEDDING_MODEL,
            dimensions=384,
            embedding=[float("nan")] + [0.0] * 383,
        )


def test_ingestion_job_lifecycle_constraints_and_error_sanitization() -> None:
    """IngestionJob enforces valid statuses, positive attempts, timestamps, and sanitization."""
    now = datetime.now(UTC)

    pending_job = IngestionJob(id=uuid.uuid4(), source_document_id=uuid.uuid4())
    assert pending_job.status == IngestionJobStatus.PENDING.value
    assert pending_job.attempt_number == 1

    completed_job = IngestionJob(
        id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        status=IngestionJobStatus.FAILED,
        started_at=now - timedelta(seconds=5),
        completed_at=now,
        error_code="OCR_TIMEOUT",
        sanitized_error_message=(
            "Failed reading C:\\Users\\admin\\secret.pdf via postgresql+psycopg://u:pw@host/db"
        ),
        attempt_number=2,
    )
    assert "C:\\Users" not in (completed_job.sanitized_error_message or "")
    assert "u:pw" not in (completed_job.sanitized_error_message or "")
    assert "<redacted-path>" in (completed_job.sanitized_error_message or "")

    # Invalid status
    with pytest.raises(ValueError):
        IngestionJob(source_document_id=uuid.uuid4(), status="cancelled")

    # Non-positive attempt_number
    with pytest.raises(ValueError, match="attempt_number"):
        IngestionJob(source_document_id=uuid.uuid4(), attempt_number=0)

    # Terminal status requires completed_at
    with pytest.raises(ValueError, match="requires completed_at"):
        IngestionJob(source_document_id=uuid.uuid4(), status=IngestionJobStatus.COMPLETED)
    with pytest.raises(ValueError, match="requires completed_at"):
        IngestionJob(source_document_id=uuid.uuid4(), status=IngestionJobStatus.FAILED)

    # completed_at before started_at rejected
    with pytest.raises(ValueError, match="earlier than started_at"):
        IngestionJob(
            source_document_id=uuid.uuid4(),
            status=IngestionJobStatus.COMPLETED,
            started_at=now,
            completed_at=now - timedelta(seconds=1),
        )


def test_ingestion_event_append_only_jsonb_and_sanitization() -> None:
    """IngestionEvent has no updated_at, uses JSONB metadata, and redacts sensitive fields."""
    assert "updated_at" not in IngestionEvent.__table__.c
    assert isinstance(IngestionEvent.__table__.c.metadata.type, JSONB)

    event = IngestionEvent(
        id=uuid.uuid4(),
        ingestion_job_id=uuid.uuid4(),
        event_type=IngestionEventType.OCR,
        event_status=IngestionEventStatus.WARNING,
        message="Low OCR confidence on /home/ubuntu/docs/scan.pdf",
        event_metadata={
            "page_number": 12,
            "mean_confidence": 64.5,
            "file_path": "C:\\temp\\upload.pdf",
            "password": "should_be_redacted",
        },
    )
    assert "<redacted-path>" in (event.message or "")
    assert event.event_metadata is not None
    assert event.event_metadata["file_path"] == "***"
    assert event.event_metadata["password"] == "***"
    assert event.event_metadata["page_number"] == 12


def test_all_fifteen_models_compile_postgresql_ddl_cleanly() -> None:
    """In-memory PostgreSQL DDL compilation succeeds for all 15 tables and indexes."""
    dialect = postgresql.dialect()
    tables = list(Base.metadata.sorted_tables)
    assert len(tables) == 24

    for table in tables:
        ddl = str(CreateTable(table).compile(dialect=dialect))
        assert f"{DEFAULT_APPLICATION_SCHEMA}.{table.name}" in ddl
        for idx in table.indexes:
            idx_ddl = str(CreateIndex(idx).compile(dialect=dialect))
            assert idx.name in idx_ddl
