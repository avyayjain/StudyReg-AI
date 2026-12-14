"""Unit tests for Phase 0 Task 5B document structure ORM models (Section, Paragraph, Table)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from studyreg.db.base import DEFAULT_APPLICATION_SCHEMA, Base
from studyreg.models import DocumentPage, Paragraph, Section, Table

pytestmark = pytest.mark.unit


def test_structure_tables_registered_and_configure_mappers_cleanly() -> None:
    """Section, Paragraph, and Table register in studyreg schema without mapper warnings."""
    configure_mappers()

    expected = {
        f"{DEFAULT_APPLICATION_SCHEMA}.sections",
        f"{DEFAULT_APPLICATION_SCHEMA}.paragraphs",
        f"{DEFAULT_APPLICATION_SCHEMA}.document_tables",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))

    for table_key in expected:
        table = Base.metadata.tables[table_key]
        assert table.schema == DEFAULT_APPLICATION_SCHEMA
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint) and constraint.name:
                assert not constraint.name.startswith(f"ck_{table.name}_ck_")


def test_composite_foreign_keys_enforce_cross_document_integrity() -> None:
    """Database-level composite FKs enforce same source_document_id across Section/Page/Item."""
    doc_page_table = DocumentPage.__table__
    doc_page_uqs = {c.name for c in doc_page_table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_document_pages_id_source_doc" in doc_page_uqs

    sec_table = Section.__table__
    sec_uqs = {c.name for c in sec_table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_sections_id_source_doc" in sec_uqs

    sec_fks = {c.name: c for c in sec_table.constraints if isinstance(c, ForeignKeyConstraint)}
    parent_fk = sec_fks["fk_sections_parent_same_doc"]
    assert [col.name for col in parent_fk.columns] == ["parent_section_id", "source_document_id"]
    assert [elem.column.name for elem in parent_fk.elements] == ["id", "source_document_id"]
    assert parent_fk.ondelete == "RESTRICT"

    for table in (Paragraph.__table__, Table.__table__):
        fks = {c.name: c for c in table.constraints if isinstance(c, ForeignKeyConstraint)}
        page_fk = fks[f"fk_{table.name}_page_same_doc"]
        sec_fk = fks[f"fk_{table.name}_section_same_doc"]

        assert [col.name for col in page_fk.columns] == ["document_page_id", "source_document_id"]
        assert [elem.column.name for elem in page_fk.elements] == ["id", "source_document_id"]
        assert page_fk.ondelete == "RESTRICT"

        assert [col.name for col in sec_fk.columns] == ["section_id", "source_document_id"]
        assert [elem.column.name for elem in sec_fk.elements] == ["id", "source_document_id"]
        assert sec_fk.ondelete == "RESTRICT"


def test_section_nesting_self_parent_and_cross_doc_guards() -> None:
    """Section supports arbitrary nesting, rejects self-parenting, and enforces same-doc parent."""
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()

    root_sec = Section(
        id=uuid.uuid4(),
        source_document_id=doc_a,
        section_number="Teil 1",
        heading="Allgemeine Bestimmungen",
        section_path="Teil 1 Allgemeine Bestimmungen",
        display_order=0,
    )
    child_sec = Section(
        id=uuid.uuid4(),
        parent=root_sec,
        section_number="§ 1",
        heading="Geltungsbereich",
        section_path="Teil 1 > § 1 Geltungsbereich",
        display_order=1,
    )
    grandchild_sec = Section(
        id=uuid.uuid4(),
        parent=child_sec,
        section_number="Abs. 1",
        heading="Anwendungsbereich",
        section_path="Teil 1 > § 1 > Abs. 1",
        display_order=2,
    )

    assert child_sec.source_document_id == doc_a
    assert grandchild_sec.source_document_id == doc_a
    assert child_sec in root_sec.children
    assert grandchild_sec in child_sec.children

    # Self-parent via parent_section_id
    with pytest.raises(ValueError, match="own parent"):
        Section(
            id=root_sec.id,
            source_document_id=doc_a,
            parent_section_id=root_sec.id,
            heading="Self",
            section_path="Self",
            display_order=0,
        )

    # Self-parent via relationship
    with pytest.raises(ValueError, match="own parent"):
        root_sec.parent = root_sec

    # Cross-document parent rejected
    other_doc_sec = Section(
        id=uuid.uuid4(),
        source_document_id=doc_b,
        heading="Other Doc",
        section_path="Other Doc",
        display_order=0,
    )
    with pytest.raises(ValueError, match="same source document"):
        Section(
            id=uuid.uuid4(),
            source_document_id=doc_a,
            parent=other_doc_sec,
            heading="Mismatch",
            section_path="Mismatch",
            display_order=1,
        )

    # DB-level self-parent check constraint exists
    sec_checks = {c.name for c in Section.__table__.constraints if isinstance(c, CheckConstraint)}
    assert "ck_sections_not_self_parent" in sec_checks
    assert "ck_sections_display_order_non_negative" in sec_checks


def test_paragraph_preserves_verbatim_text_and_rejects_cross_doc_section() -> None:
    """Paragraph keeps raw formatting verbatim and blocks mismatched page/section documents."""
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()

    page_a = DocumentPage(id=uuid.uuid4(), source_document_id=doc_a, page_number=1)
    sec_a = Section(
        id=uuid.uuid4(),
        source_document_id=doc_a,
        heading="§ 1",
        section_path="§ 1",
        display_order=0,
    )
    sec_b = Section(
        id=uuid.uuid4(),
        source_document_id=doc_b,
        heading="§ 1 (Other)",
        section_path="§ 1 (Other)",
        display_order=0,
    )

    raw_text = "  (1) Diese Prüfungsordnung gilt\nfür alle Studierenden.  "
    para = Paragraph(
        id=uuid.uuid4(),
        document_page=page_a,
        section=sec_a,
        paragraph_number="(1)",
        display_order=0,
        text=raw_text,
    )
    assert para.source_document_id == doc_a
    assert para.text == raw_text

    # Optional section allowed
    orphan_para = Paragraph(
        id=uuid.uuid4(),
        document_page=page_a,
        section=None,
        display_order=1,
        text="Anlage ohne Abschnitt.",
    )
    assert orphan_para.section is None
    assert orphan_para.source_document_id == doc_a

    # Cross-document section rejected
    with pytest.raises(ValueError, match="same source document"):
        Paragraph(
            id=uuid.uuid4(),
            document_page=page_a,
            section=sec_b,
            display_order=2,
            text="Invalid link",
        )

    with pytest.raises(ValueError, match="text"):
        Paragraph(document_page=page_a, display_order=3, text="   ")


def test_table_supports_headerless_and_merged_cells_and_rejects_cross_doc() -> None:
    """Table stores JSONB + Markdown, supports headerless/merged cells, and enforces same-doc."""
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()

    page_a = DocumentPage(id=uuid.uuid4(), source_document_id=doc_a, page_number=5)
    sec_b = Section(
        id=uuid.uuid4(),
        source_document_id=doc_b,
        heading="Anlage",
        section_path="Anlage",
        display_order=0,
    )

    # Headerless table with merged-cell span metadata
    headerless_payload = {
        "has_header": False,
        "headers": None,
        "rows": [
            [{"text": "1. Semester", "rowspan": 2, "colspan": 1}, "Mathematik I", "8 ECTS"],
            [None, "Programmierung", "6 ECTS"],
        ],
        "merged_cells": [{"row": 0, "col": 0, "rowspan": 2, "colspan": 1}],
    }
    table_obj = Table(
        id=uuid.uuid4(),
        document_page=page_a,
        section=None,
        table_number="Tabelle 1",
        caption="Studienverlaufsplan (Auszug)",
        structured_data=headerless_payload,
        markdown_text="| 1. Semester | Mathematik I | 8 ECTS |\n| | Programmierung | 6 ECTS |",
        extraction_metadata={"extractor": "docling", "confidence": 0.96},
    )

    assert table_obj.source_document_id == doc_a
    assert table_obj.structured_data["has_header"] is False
    assert table_obj.structured_data["merged_cells"][0]["rowspan"] == 2
    assert isinstance(Table.__table__.c.structured_data.type, JSONB)
    assert isinstance(Table.__table__.c.extraction_metadata.type, JSONB)

    with pytest.raises(ValueError, match="same source document"):
        Table(
            id=uuid.uuid4(),
            document_page=page_a,
            section=sec_b,
            structured_data={"rows": [["A", "B"]]},
            markdown_text="| A | B |",
        )

    with pytest.raises(ValueError, match="rows"):
        Table(
            document_page=page_a,
            structured_data={"headers": ["Col1"]},
            markdown_text="| Col1 |",
        )


def test_all_seven_models_compile_postgresql_ddl_cleanly() -> None:
    """In-memory PostgreSQL DDL compilation succeeds for structure tables and all metadata."""
    dialect = postgresql.dialect()
    tables = list(Base.metadata.sorted_tables)
    assert len(tables) >= 7

    for table in tables:
        ddl = str(CreateTable(table).compile(dialect=dialect))
        assert f"{DEFAULT_APPLICATION_SCHEMA}.{table.name}" in ddl
        for idx in table.indexes:
            idx_ddl = str(CreateIndex(idx).compile(dialect=dialect))
            assert idx.name in idx_ddl
