"""Unit tests for Phase 2B cross-reference extraction, bounded orchestrator, and visual bboxes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from studyreg.crossref import (
    CrossReferenceExtractor,
    classify_relationship_type,
    normalize_legal_identifier,
)
from studyreg.ingestion.chunking import chunk_reconstructed_document
from studyreg.ingestion.reconstruction import reconstruct_document
from studyreg.models.enums import MembershipStatus, ProgramMembershipRole
from studyreg.providers.document_parser.schemas import (
    BoundingBox,
    ContentBlock,
    ContentBlockType,
    DocumentExtractionResult,
    ExtractedPage,
    ExtractedTable,
    ExtractionConfiguration,
    ExtractionDocumentStatus,
    ExtractionMethod,
    PageExtractionStatus,
    TableCell,
)
from studyreg.qa.orchestrator import CrossReferenceOrchestrator, OrchestratorConfig
from studyreg.retrieval.schemas import HybridRetrievalResult, RerankedCandidate, RetrievalScope
from studyreg.security.principals import HumanPrincipal, ProgramMembershipGrant

pytestmark = pytest.mark.unit


def test_normalize_legal_identifier_and_relationship_classification() -> None:
    assert normalize_legal_identifier("§12 Absatz 3 Satz 1") == ("section", "§ 12 Abs. 3 S. 1")
    assert normalize_legal_identifier("Section 4.2") == ("section", "Section 4.2")
    assert normalize_legal_identifier("Anlage 2") == ("annex", "Anlage 2")

    # Never infer SUPERSEDES or REPEALS from mere mention
    rel, _ = classify_relationship_type("Siehe § 12 APO für weitere Details.")
    assert rel == "REFERENCES"

    rel_amend, _ = classify_relationship_type("Diese Änderungsordnung ändert § 12 Abs. 3 APO.")
    assert rel_amend == "AMENDS"

    rel_repeal, _ = classify_relationship_type("This ordinance repeals Section 4.2.")
    assert rel_repeal == "REPEALS"

    rel_trans, _ = classify_relationship_type("Übergangsbestimmungen zu § 7 Abs. 3 APO.")
    assert rel_trans == "TRANSITIONAL_RULE_FOR"


def test_extractor_detects_german_and_english_patterns_and_deduplicates() -> None:
    extractor = CrossReferenceExtractor()
    doc_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    ver_id = uuid.uuid4()

    text = (
        "Gemäß § 12 Abs. 3 APO und Anlage 2 gelten die Fristen. "
        "Siehe auch § 12 Abs. 3 APO sowie Section 4.2 of the examination regulations "
        "and Article 5."
    )
    refs = extractor.extract_from_text(
        text,
        source_document_id=doc_id,
        source_regulation_id=reg_id,
        source_regulation_version_id=ver_id,
        source_page_number=3,
    )
    norm_ids = [r.normalized_identifier for r in refs]
    assert "§ 12 Abs. 3" in norm_ids
    assert "Anlage 2" in norm_ids
    assert "Section 4.2" in norm_ids
    assert "Article 5" in norm_ids
    # Duplicate § 12 Abs. 3 APO deduplicated
    assert norm_ids.count("§ 12 Abs. 3") == 1


def test_visual_bounding_boxes_persist_through_reconstruction_and_chunking() -> None:
    doc_id = str(uuid.uuid4())
    cfg = ExtractionConfiguration(source_document_id=doc_id)
    extraction = DocumentExtractionResult(
        source_document_id=doc_id,
        source_sha256="a" * 64,
        parser_provider_name="pdfplumber_tesseract",
        parser_provider_version="1.0.0",
        extraction_configuration=cfg,
        source_page_count=1,
        extracted_page_count=1,
        processing_status=ExtractionDocumentStatus.COMPLETED,
        pages=(
            ExtractedPage(
                page_number=1,
                width_points=595.0,
                height_points=842.0,
                rotation_degrees=0,
                status=PageExtractionStatus.COMPLETED,
                content_blocks=(
                    ContentBlock(
                        block_id="p1_b0",
                        block_type=ContentBlockType.HEADING,
                        text="§ 14 Masterarbeit",
                        reading_order_index=0,
                        page_number=1,
                        bounding_box=BoundingBox(x0=50.0, y0=80.0, x1=300.0, y1=100.0),
                        extraction_method=ExtractionMethod.NATIVE_TEXT,
                        heading_level=2,
                    ),
                    ContentBlock(
                        block_id="p1_b1",
                        block_type=ContentBlockType.PARAGRAPH,
                        text="Die Bearbeitungszeit beträgt sechs Monate.",
                        reading_order_index=1,
                        page_number=1,
                        bounding_box=BoundingBox(x0=50.0, y0=110.0, x1=450.0, y1=140.0),
                        extraction_method=ExtractionMethod.NATIVE_TEXT,
                    ),
                ),
                tables=(
                    ExtractedTable(
                        table_id="p1_t0",
                        page_number=1,
                        reading_order_index=2,
                        bounding_box=BoundingBox(x0=50.0, y0=200.0, x1=450.0, y1=300.0),
                        row_count=2,
                        column_count=2,
                        cells=(
                            TableCell(row=0, column=0, text="Modul", is_header=True),
                            TableCell(row=0, column=1, text="ECTS", is_header=True),
                            TableCell(row=1, column=0, text="Thesis"),
                            TableCell(row=1, column=1, text="30"),
                        ),
                    ),
                ),
            ),
        ),
    )

    reconstructed = reconstruct_document(extraction)
    assert len(reconstructed.paragraphs) == 1
    assert reconstructed.paragraphs[0].bounding_box == {
        "x0": 50.0,
        "y0": 110.0,
        "x1": 450.0,
        "y1": 140.0,
        "coordinate_system": "pdf_points_top_left",
    }

    chunking = chunk_reconstructed_document(reconstructed, source_document_id=doc_id)
    assert len(chunking.chunks) == 2
    para_regions = chunking.chunks[0].chunk_metadata["visual_regions"]
    table_regions = chunking.chunks[1].chunk_metadata["visual_regions"]
    assert para_regions[0]["element_type"] == "paragraph"
    assert para_regions[0]["x0"] == 50.0
    assert table_regions[0]["element_type"] == "table"
    assert table_regions[0]["y1"] == 300.0


def test_orchestrator_bounded_two_hop_cycle_detection_and_scope_enforcement() -> None:
    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    reg_a = uuid.uuid4()
    ver_a = uuid.uuid4()
    reg_b = uuid.uuid4()
    ver_b = uuid.uuid4()
    reg_c = uuid.uuid4()
    ver_c = uuid.uuid4()

    principal = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="https://dev.local",
        external_subject="u-1",
        global_role=None,
        is_active=True,
        token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        memberships=(
            ProgramMembershipGrant(
                study_program_id=prog_id,
                institution_id=inst_id,
                role=ProgramMembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
                granted_at=datetime.now(UTC),
                expires_at=None,
            ),
        ),
    )

    cand_a = RerankedCandidate(
        chunk_id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        regulation_id=reg_a,
        regulation_version_id=ver_a,
        institution_id=inst_id,
        study_program_id=prog_id,
        section_id=None,
        content="Siehe § 12 APO für Prüfungsfristen.",
        language="de",
        page_start=1,
        page_end=1,
        rrf_score=0.05,
        rerank_score=0.9,
        rank=1,
        provider="mock",
    )
    cand_b = RerankedCandidate(
        chunk_id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        regulation_id=reg_b,
        regulation_version_id=ver_b,
        institution_id=inst_id,
        study_program_id=prog_id,
        section_id=None,
        content="§ 12 APO verweist auf Artikel 5 der FPO.",
        language="de",
        page_start=2,
        page_end=2,
        rrf_score=0.04,
        rerank_score=0.85,
        rank=1,
        provider="mock",
    )
    cand_c = RerankedCandidate(
        chunk_id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        regulation_id=reg_c,
        regulation_version_id=ver_c,
        institution_id=inst_id,
        study_program_id=prog_id,
        section_id=None,
        content="Artikel 5 der FPO verweist zurück auf § 12 APO.",
        language="en",
        page_start=4,
        page_end=4,
        rrf_score=0.03,
        rerank_score=0.80,
        rank=1,
        provider="mock",
    )

    retriever = MagicMock()

    def fake_retrieve(_session, *, query, query_vector, scope: RetrievalScope):
        if scope.regulation_version_id is None:
            return HybridRetrievalResult(
                candidates=(cand_a,),
                reranked=True,
                bm25_candidate_count=1,
                vector_candidate_count=1,
                rrf_candidate_count=1,
            )
        if scope.regulation_version_id == ver_b:
            return HybridRetrievalResult(
                candidates=(cand_b,),
                reranked=True,
                bm25_candidate_count=1,
                vector_candidate_count=1,
                rrf_candidate_count=1,
            )
        if scope.regulation_version_id == ver_c:
            return HybridRetrievalResult(
                candidates=(cand_c,),
                reranked=True,
                bm25_candidate_count=1,
                vector_candidate_count=1,
                rrf_candidate_count=1,
            )
        return HybridRetrievalResult(candidates=(), reranked=False)

    retriever.retrieve.side_effect = fake_retrieve

    # Resolver returns ver_b for APO, ver_c for FPO (creating a cycle back to ver_b)
    resolver = MagicMock()

    def fake_resolve(_session, *, institution_id, references):
        from dataclasses import replace

        out = []
        for r in references:
            if r.target_hint and "APO" in r.target_hint:
                out.append(
                    replace(
                        r,
                        resolution_status="resolved",
                        target_regulation_id=reg_b,
                        target_regulation_version_id=ver_b,
                    )
                )
            elif r.target_hint and "FPO" in r.target_hint:
                out.append(
                    replace(
                        r,
                        resolution_status="resolved",
                        target_regulation_id=reg_c,
                        target_regulation_version_id=ver_c,
                    )
                )
            else:
                out.append(r)
        return out

    resolver.resolve.side_effect = fake_resolve

    session = MagicMock()
    session.get.return_value = MagicMock(
        id=prog_id,
        institution_id=inst_id,
        corpus_fingerprint="fp-1",
        is_active=True,
    )

    orchestrator = CrossReferenceOrchestrator(
        retriever=retriever,
        resolver=resolver,
        config=OrchestratorConfig(max_hops=2, max_references_per_hop=5, max_graph_nodes=15),
    )
    res = orchestrator.run(
        session,
        principal=principal,
        study_program_id=prog_id,
        institution_id=inst_id,
        question="Welche Frist gilt?",
        query_vector=[0.1] * 384,
    )

    assert res.multi_regulation_used is True
    assert res.regulations_consulted_count == 3
    assert res.cross_reference_hops == 2
    assert len(res.retrieval.candidates) == 3
    # Cycle back to ver_b was skipped, so retrieve called exactly 3 times (initial + ver_b + ver_c)
    assert retriever.retrieve.call_count == 3
