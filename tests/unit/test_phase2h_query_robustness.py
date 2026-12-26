"""Regression tests for Phase 2H Unicode/umlaut query normalization."""

from __future__ import annotations

import unicodedata

from studyreg.retrieval.lexical.scoped_python import tokenize


def test_tokenize_normalizes_nfc_and_german_umlauts() -> None:
    nfd = unicodedata.normalize("NFD", "Prüfungsordnung Rücktritt gemäß § 14 Abs. 2")
    assert tokenize(nfd) == tokenize("Pruefungsordnung Ruecktritt gemaess §14 Abs. 2")
    assert "pruefungsordnung" in tokenize("Prüfungsordnung")
    assert "ruecktritt" in tokenize("Rücktritt")
    assert "gemaess" in tokenize("gemäß")
    assert "moeglich" in tokenize("möglich")


def test_tokenize_preserves_legal_ids_numbers_dates_and_negation() -> None:
    tokens = tokenize("Nicht nach § 14 Abs. 2, 30 ECTS, 01.10.2025, kein Rücktritt")
    assert "nicht" in tokens
    assert "kein" in tokens
    assert "§14" in tokens
    assert "30" in tokens
    assert "ects" in tokens
    assert "01.10.2025" in tokens
    assert "ruecktritt" in tokens


def test_optimize_query_strips_filler_and_preserves_legal_meaning() -> None:
    from studyreg.qa.optimizer import optimize_query

    q_en = "Hi, I wanted to know whether I cannot withdraw after § 14 Abs. 2 deadline?"
    opt_en = optimize_query(q_en)
    assert "Hi," not in opt_en
    assert "cannot" in opt_en
    assert "§ 14 Abs. 2" in opt_en

    q_de = "Hallo, ich wollte mal wissen ob 30 ECTS reichen?"
    opt_de = optimize_query(q_de)
    assert "Hallo" not in opt_de
    assert "30 ECTS" in opt_de

    # Short query never stripped below 3 words
    assert optimize_query("Hey, deadline?") == "Hey, deadline?"


def test_deduplicate_evidence_and_compact_format() -> None:
    import uuid

    from studyreg.qa.optimizer import deduplicate_evidence, format_compact_context_blocks
    from studyreg.qa.schemas import EvidenceItem

    cid = uuid.uuid4()
    e1 = EvidenceItem(
        evidence_id="E1",
        chunk_id=cid,
        source_document_id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=None,
        content="30 ECTS",
        sanitized_context_text="30 ECTS",
        language="en",
        page_start=4,
        page_end=4,
        rrf_score=0.03,
        rerank_score=1.0,
        rank=1,
    )
    e2_dup = EvidenceItem(
        evidence_id="E2",
        chunk_id=uuid.uuid4(),
        source_document_id=e1.source_document_id,
        regulation_id=e1.regulation_id,
        regulation_version_id=e1.regulation_version_id,
        institution_id=e1.institution_id,
        study_program_id=e1.study_program_id,
        section_id=None,
        content="30  ECTS",
        sanitized_context_text="30  ECTS",
        language="en",
        page_start=4,
        page_end=4,
        rrf_score=0.02,
        rerank_score=0.9,
        rank=2,
    )
    deduped = deduplicate_evidence([e1, e1, e2_dup])
    assert len(deduped) == 1
    blocks = format_compact_context_blocks(deduped)
    assert blocks == [f'<ev id="{cid}" p="4-4">\n30 ECTS\n</ev>']
    assert "source_document_id" not in blocks[0]
