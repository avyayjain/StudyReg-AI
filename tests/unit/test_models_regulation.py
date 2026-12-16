"""Unit tests for Phase 0 Task 5A ORM models, constraints, and storage-key validators."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

from studyreg.db.base import DEFAULT_APPLICATION_SCHEMA, Base
from studyreg.models import (
    DocumentLanguage,
    DocumentPage,
    DocumentType,
    ExtractionMethod,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    SourceDocument,
)
from studyreg.models.validators import validate_sha256_checksum, validate_storage_key

pytestmark = pytest.mark.unit

VALID_SHA256 = "a" * 64


def test_metadata_registers_all_four_tables_in_studyreg_schema() -> None:
    """All four regulation tables register under schema 'studyreg' with clean names."""
    expected = {
        f"{DEFAULT_APPLICATION_SCHEMA}.regulations",
        f"{DEFAULT_APPLICATION_SCHEMA}.regulation_versions",
        f"{DEFAULT_APPLICATION_SCHEMA}.source_documents",
        f"{DEFAULT_APPLICATION_SCHEMA}.document_pages",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))

    for table in Base.metadata.tables.values():
        assert table.schema == DEFAULT_APPLICATION_SCHEMA
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint) and constraint.name:
                assert not constraint.name.startswith(f"ck_{table.name}_ck_")


def test_foreign_keys_restrict_cascading_deletion() -> None:
    """Foreign keys prevent silent cascade deletion of historical regulation records."""
    expected_fk_counts = {
        "regulation_versions": 1,
        "source_documents": 3,  # regulation_version_id FK + composite active_ingestion_job_id FK
        "document_pages": 1,
    }
    for table_name, expected_count in expected_fk_counts.items():
        table = Base.metadata.tables[f"{DEFAULT_APPLICATION_SCHEMA}.{table_name}"]
        assert len(table.foreign_keys) == expected_count
        assert all(fk.ondelete == "RESTRICT" for fk in table.foreign_keys)


def test_regulation_version_partial_unique_index_and_constraints() -> None:
    """RegulationVersion defines unique (regulation_id, version_label) and single-current index."""
    table = RegulationVersion.__table__

    unique_names = {c.name for c in table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_regulation_versions_reg_id_label" in unique_names

    check_names = {c.name for c in table.constraints if isinstance(c, CheckConstraint)}
    assert "ck_regulation_versions_valid_date_order" in check_names

    partial_idx = next(
        (idx for idx in table.indexes if idx.name == "uq_regulation_versions_single_current"),
        None,
    )
    assert partial_idx is not None
    assert partial_idx.unique is True
    where_clause = partial_idx.dialect_options["postgresql"]["where"]
    assert where_clause is not None
    assert "is_current IS TRUE" in str(where_clause)


def test_regulation_and_version_validation_and_relationships() -> None:
    """Regulation and RegulationVersion enforce non-empty text and valid_to > valid_from."""
    institution_id = uuid.uuid4()
    reg = Regulation(
        id=uuid.uuid4(),
        institution_id=institution_id,
        title="Bachelor Prüfungsordnung Informatik",
        regulation_code="FPO-INF-B",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    version = RegulationVersion(
        id=uuid.uuid4(),
        regulation=reg,
        version_label="PO 2022",
        valid_from=date(2022, 10, 1),
        valid_to=date(2026, 9, 30),
        publication_date=date(2022, 7, 15),
        is_current=True,
    )

    assert version.regulation is reg
    assert version in reg.versions
    assert reg.created_at.tzinfo is UTC

    with pytest.raises(ValueError, match="title"):
        Regulation(institution_id=institution_id, title="   ")

    with pytest.raises(ValueError, match="valid_to"):
        RegulationVersion(
            regulation_id=reg.id,
            version_label="PO 2023",
            valid_from=date(2023, 10, 1),
            valid_to=date(2023, 10, 1),
        )

    # Order-independent validation when valid_to is passed before valid_from
    with pytest.raises(ValueError, match="valid_to"):
        RegulationVersion(
            regulation_id=reg.id,
            version_label="PO 2024",
            valid_to=date(2022, 1, 1),
            valid_from=date(2024, 1, 1),
        )


def test_source_document_constraints_and_validation() -> None:
    """SourceDocument validates language, type, status, checksum, page_count, and storage_key."""
    doc = SourceDocument(
        id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        language="DE",
        document_type=DocumentType.ORIGINAL,
        original_filename="PO_Informatik_2022.pdf",
        storage_key="regulations/po-2022/original.pdf",
        sha256_checksum="A" * 64,
        page_count=42,
        processing_status=ProcessingStatus.PENDING,
    )

    assert doc.language == DocumentLanguage.DE.value
    assert doc.sha256_checksum == VALID_SHA256
    assert doc.document_type == "original"
    assert doc.processing_status == "pending"

    table = SourceDocument.__table__
    unique_names = {c.name for c in table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_source_documents_storage_key" in unique_names
    assert "uq_source_documents_version_checksum" in unique_names

    with pytest.raises(ValueError, match="Unsupported language"):
        SourceDocument(
            regulation_version_id=uuid.uuid4(),
            language="fr",
            document_type="original",
            original_filename="doc.pdf",
            storage_key="docs/doc.pdf",
            sha256_checksum=VALID_SHA256,
        )

    with pytest.raises(ValueError, match="page_count"):
        SourceDocument(
            regulation_version_id=uuid.uuid4(),
            language="en",
            document_type="translation",
            original_filename="doc.pdf",
            storage_key="docs/doc2.pdf",
            sha256_checksum=VALID_SHA256,
            page_count=-1,
        )


@pytest.mark.parametrize(
    "valid_key",
    [
        "doc.pdf",
        "documents/original.pdf",
        "documents/document..pdf",
        "regulations/inf-2022/original.pdf",
        "tenants/uni-a/po_2024-v1.pdf",
    ],
)
def test_validate_storage_key_accepts_safe_relative_paths(valid_key: str) -> None:
    """Safe relative POSIX storage keys (including '..' inside filenames) pass validation."""
    assert validate_storage_key(valid_key) == valid_key
    doc = SourceDocument(
        regulation_version_id=uuid.uuid4(),
        language="de",
        document_type="original",
        original_filename="original.pdf",
        storage_key=valid_key,
        sha256_checksum=VALID_SHA256,
    )
    assert doc.storage_key == valid_key


@pytest.mark.parametrize(
    "unsafe_key",
    [
        "",
        "   ",
        " leading-space.pdf",
        "trailing-space.pdf ",
        "bad\x00name.pdf",
        "bad\x7fname.pdf",
        "/etc/passwd",
        "/documents/original.pdf",
        "/regulations/doc.pdf",
        "C:\\documents\\original.pdf",
        "C:\\regulations\\doc.pdf",
        "C:/documents/original.pdf",
        "C:/regulations/doc.pdf",
        "\\\\server\\share\\original.pdf",
        "regulations\\doc.pdf",
        "//server/share/doc.pdf",
        "regulations//doc.pdf",
        "regulations/",
        ".",
        "..",
        "./original.pdf",
        "../original.pdf",
        "../secret.pdf",
        "documents/../original.pdf",
        "regulations/../secret.pdf",
        "regulations/./doc.pdf",
    ],
)
def test_validate_storage_key_rejects_unsafe_paths(unsafe_key: str) -> None:
    """Absolute paths, backslashes, UNC, drive letters, and '.'/'..' segments are rejected."""
    with pytest.raises(ValueError):
        validate_storage_key(unsafe_key)
    with pytest.raises(ValueError):
        SourceDocument(
            regulation_version_id=uuid.uuid4(),
            language="de",
            document_type="original",
            original_filename="original.pdf",
            storage_key=unsafe_key,
            sha256_checksum=VALID_SHA256,
        )


def test_source_document_storage_key_check_constraint_matches_policy() -> None:
    """PostgreSQL CHECK constraint rejects traversal segments without banning 'document..pdf'."""
    checks = {
        c.name: str(c.sqltext)
        for c in SourceDocument.__table__.constraints
        if isinstance(c, CheckConstraint)
    }
    sql_expr = checks["ck_source_documents_storage_key_safe"]
    assert "NOT LIKE '%..%'" not in sql_expr
    assert "NOT LIKE '%%..%%'" not in sql_expr
    assert "(^|/)\\.\\.?(/|$)" in sql_expr
    assert "^[A-Za-z]:" in sql_expr
    assert "\\\\" in sql_expr


@pytest.mark.parametrize(
    "bad_hash",
    [
        "",
        "abc",
        "a" * 63,
        "a" * 65,
        "z" * 64,
        "0123456789abcdef" * 3 + "0123456789abcdeg",
    ],
)
def test_validate_sha256_checksum_rejects_invalid_values(bad_hash: str) -> None:
    """SHA-256 validator requires exactly 64 hex characters."""
    with pytest.raises(ValueError):
        validate_sha256_checksum(bad_hash)


def test_document_page_constraints_jsonb_and_validation() -> None:
    """DocumentPage enforces positive 1-based page numbers, unique pairs, and JSONB metadata."""
    page = DocumentPage(
        id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        page_number=1,
        extracted_text="§ 1 Geltungsbereich",
        extraction_method=ExtractionMethod.NATIVE_TEXT,
        extraction_metadata={"dpi": 150, "has_tables": False},
    )
    assert page.page_number == 1
    assert page.extraction_method == "native_text"

    table = DocumentPage.__table__
    assert isinstance(table.c.extraction_metadata.type, JSONB)
    unique_names = {c.name for c in table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_document_pages_doc_id_page_num" in unique_names

    for bad_page in (0, -1, True):
        with pytest.raises(ValueError, match="page_number"):
            DocumentPage(
                source_document_id=uuid.uuid4(),
                page_number=bad_page,
                extraction_method="pending",
            )
