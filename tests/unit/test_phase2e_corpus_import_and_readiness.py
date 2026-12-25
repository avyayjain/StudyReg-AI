"""Unit tests for Phase 2E discovery registry, PDF inspection, splits, and readiness audit."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest

from studyreg.eval import (
    CorpusSourceMapping,
    GoldenDataset,
    GoldenEvaluationCase,
    assign_evaluation_splits,
    audit_dataset_readiness,
    inspect_local_pdf_artifact,
    load_corpus_registry,
    load_source_mappings,
)
from studyreg.eval.__main__ import main as eval_cli_main


def test_phase2e_discovery_registry_validates_with_zero_fabricated_checksums() -> None:
    registry, report = load_corpus_registry(Path("eval/corpus/source_registry.json"))
    assert report.is_valid is True
    assert len(report.errors) == 0
    assert registry.is_template is False
    assert len(registry.sources) == 7

    institutions = {s.institution_code for s in registry.sources}
    assert institutions == {"HTW-BERLIN", "TU-BERLIN"}

    program_codes = {s.program_code for s in registry.sources if s.program_code}
    assert {"MPMD", "AI-M", "IMI-M", "MBAE-LSM"}.issubset(program_codes)

    for src in registry.sources:
        assert src.verification_status == "pending_verification"
        assert src.sha256_checksum is None
        assert src.local_relative_path is None


def test_inspect_local_pdf_artifact_validates_header_and_blocks_escape(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    pdf = raw / "official.pdf"
    data = b"%PDF-1.7\nHTW Berlin Test\n"
    pdf.write_bytes(data)

    info = inspect_local_pdf_artifact(pdf, corpus_root=tmp_path)
    assert info.is_pdf_header_valid is True
    assert info.byte_size == len(data)
    assert info.sha256_checksum == hashlib.sha256(data).hexdigest()
    assert info.local_relative_path == "raw/official.pdf"

    fake = raw / "not_a_pdf.pdf"
    fake.write_bytes(b"<html>mirror</html>")
    bad_info = inspect_local_pdf_artifact(fake, corpus_root=tmp_path)
    assert bad_info.is_pdf_header_valid is False

    outside = tmp_path.parent / "outside.pdf"
    with pytest.raises(ValueError, match="escapes corpus_root"):
        inspect_local_pdf_artifact(outside, corpus_root=tmp_path)


def test_splits_keep_regulation_family_together_without_leakage() -> None:
    inst = uuid.uuid4()
    prog = uuid.uuid4()
    reg_family = uuid.uuid4()
    ver_old = uuid.uuid4()
    ver_new = uuid.uuid4()

    dataset = GoldenDataset(
        dataset_name="split-test",
        dataset_version="2e.1",
        is_synthetic_example=False,
        cases=[
            GoldenEvaluationCase(
                case_id="c-v1",
                language="de",
                question="Was gilt nach Version 1?",
                study_program_id=prog,
                institution_id=inst,
                expected_regulation_ids=[reg_family],
                expected_version_ids=[ver_old],
                answerability="answerable",
                expected_answer_facts=["Regel A"],
                annotation_provenance="gold-verified:rev1+rev2:2026-12-25",
            ),
            GoldenEvaluationCase(
                case_id="c-v2",
                language="en",
                question="What applies under Version 2?",
                study_program_id=prog,
                institution_id=inst,
                expected_regulation_ids=[reg_family],
                expected_version_ids=[ver_new],
                answerability="answerable",
                expected_answer_facts=["Rule B"],
                annotation_provenance="gold-verified:rev1+rev2:2026-12-25",
            ),
        ],
    )
    splits1 = assign_evaluation_splits(dataset, dev_ratio=0.5)
    splits2 = assign_evaluation_splits(dataset, dev_ratio=0.5)
    assert splits1 == splits2
    assert splits1["c-v1"] == splits1["c-v2"]


def test_audit_dataset_readiness_checks_provenance_and_mappings(tmp_path: Path) -> None:
    inst = uuid.uuid4()
    prog = uuid.uuid4()
    reg = uuid.uuid4()
    ver = uuid.uuid4()
    doc = uuid.uuid4()

    dataset = GoldenDataset(
        dataset_name="audit-test",
        dataset_version="2e.1",
        is_synthetic_example=False,
        cases=[
            GoldenEvaluationCase(
                case_id="g1",
                language="de",
                question="Frage 1?",
                study_program_id=prog,
                institution_id=inst,
                expected_regulation_ids=[reg],
                expected_version_ids=[ver],
                expected_source_document_ids=[doc],
                answerability="answerable",
                expected_answer_facts=["30 ECTS"],
                annotation_provenance="gold-verified:r1+r2:2026-12-25",
            ),
            GoldenEvaluationCase(
                case_id="h1",
                language="en",
                question="Question 2?",
                study_program_id=prog,
                institution_id=inst,
                expected_regulation_ids=[reg],
                expected_version_ids=[ver],
                expected_source_document_ids=[doc],
                answerability="answerable",
                expected_answer_facts=["3 attempts"],
                annotation_provenance="human-reviewed:r1:2026-12-25",
            ),
        ],
    )
    mapping_file = tmp_path / "source_mappings.json"
    mapping_file.write_text(
        json.dumps(
            [
                CorpusSourceMapping(
                    source_id="htw-mpmd-stpo-current",
                    institution_id=inst,
                    study_program_id=prog,
                    regulation_id=reg,
                    regulation_version_id=ver,
                    source_document_id=doc,
                ).model_dump(mode="json")
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_source_mappings(mapping_file)
    audit = audit_dataset_readiness(dataset, mappings=loaded)
    assert audit.provenance_counts == {
        "gold_verified": 1,
        "human_reviewed": 1,
        "machine_candidate": 0,
        "other": 0,
    }
    assert len(audit.unmapped_references) == 0
    assert audit.is_ready_for_real_eval is False  # h1 not gold-verified

    missing_audit = audit_dataset_readiness(dataset, mappings=[])
    assert len(missing_audit.unmapped_references) == 6


def test_cli_inspect_pdf_and_audit_dataset(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    pdf = raw / "ok.pdf"
    pdf.write_bytes(b"%PDF-1.4\ncontent\n")

    assert eval_cli_main(["inspect-pdf", "--path", str(pdf), "--corpus-root", str(tmp_path)]) == 0
    assert eval_cli_main(["audit-dataset", "--dataset-dir", "eval/examples"]) == 0
    assert eval_cli_main(["validate-corpus", "--registry", "eval/corpus/source_registry.json"]) == 0
