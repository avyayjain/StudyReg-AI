"""Unit tests for Phase 2D corpus governance, validation, CLI, and subgroup reporting."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date
from pathlib import Path

import pytest

from studyreg.eval import (
    CorpusSourceMapping,
    CorpusSourceRecord,
    CorpusSourceRegistry,
    GoldenDataset,
    GoldenEvaluationCase,
    build_evaluation_report,
    compute_registry_fingerprint,
    load_corpus_registry,
    validate_corpus_registry,
    write_evaluation_report,
)
from studyreg.eval.__main__ import main as eval_cli_main
from studyreg.eval.qa_runner import QACaseEvalResult
from studyreg.eval.reporting import compute_subgroup_breakdowns
from studyreg.eval.retrieval_runner import RetrievalCaseResult


def _base_source(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "source_id": "htw-apo-2025",
        "official_title": "Rahmenstudien- und -prüfungsordnung",
        "issuing_institution": "HTW Berlin",
        "issuing_authority": "Akademischer Senat",
        "regulation_type": "general_examination_regulation",
        "language": "de",
        "document_format": "pdf",
        "institution_code": "HTW-BERLIN",
        "regulation_version": "2025.1",
        "official_publication_url": "https://www.htw-berlin.de/amb/apo-2025.pdf",
        "licence_and_access_rights": "Official gazette; local-only raw copy.",
    }
    data.update(overrides)
    return data


def test_template_registry_validates_offline_with_warnings() -> None:
    registry, report = load_corpus_registry(Path("eval/corpus/source_registry.template.json"))
    assert registry.is_template is True
    assert report.is_valid is True
    assert report.source_count == 1
    assert len(report.errors) == 0
    assert len(report.warnings) >= 1
    assert len(report.fingerprint) == 64


def test_registry_fingerprint_is_deterministic() -> None:
    r1 = CorpusSourceRegistry(
        registry_name="test-reg",
        registry_version="1.0",
        sources=[CorpusSourceRecord(**_base_source())],
    )
    r2 = CorpusSourceRegistry(
        registry_name="test-reg",
        registry_version="1.0",
        sources=[CorpusSourceRecord(**_base_source())],
    )
    assert compute_registry_fingerprint(r1) == compute_registry_fingerprint(r2)


def test_validation_rejects_duplicates_and_bad_references() -> None:
    s1 = CorpusSourceRecord(**_base_source(source_id="src-1"))
    s2 = CorpusSourceRecord(**_base_source(source_id="src-1"))
    dup_report = validate_corpus_registry(
        CorpusSourceRegistry(registry_name="dup", registry_version="1.0", sources=[s1, s2])
    )
    assert dup_report.is_valid is False
    assert any(e.code == "DUPLICATE_SOURCE_ID" for e in dup_report.errors)

    s_missing_ref = CorpusSourceRecord(
        **_base_source(
            source_id="src-2",
            amends_source_ids=["nonexistent-amend"],
            supersedes_source_ids=["nonexistent-sup"],
        )
    )
    ref_report = validate_corpus_registry(
        CorpusSourceRegistry(registry_name="refs", registry_version="1.0", sources=[s_missing_ref])
    )
    assert ref_report.is_valid is False
    codes = {e.code for e in ref_report.errors}
    assert "MISSING_AMENDMENT_TARGET" in codes
    assert "MISSING_SUPERSESSION_TARGET" in codes


@pytest.mark.parametrize(
    "bad_override,match",
    [
        ({"language": "fr"}, "Input should be"),
        ({"regulation_type": "blog_post"}, "Input should be"),
        ({"effective_from": "2026-05-01", "effective_to": "2025-05-01"}, "effective_to"),
        ({"sha256_checksum": "not-a-hex"}, "64-character"),
        ({"local_relative_path": "/etc/passwd"}, "Absolute path"),
        ({"local_relative_path": r"C:\Windows\System32\a.pdf"}, "Absolute path|Drive-letter"),
        ({"local_relative_path": "../secret.pdf"}, "Directory traversal"),
        ({"official_publication_url": "ftp://example.com/a.pdf"}, "http or https"),
        ({"amends_source_ids": ["htw-apo-2025"]}, "cannot amend itself"),
        ({"supersedes_source_ids": ["a", "a"]}, "Duplicate supersedes_source_ids"),
    ],
)
def test_source_record_rejects_invalid_fields(bad_override: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        CorpusSourceRecord(**_base_source(**bad_override))


def test_sha256_verification_matches_and_detects_mismatch(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    pdf = raw_dir / "sample.pdf"
    content = b"%PDF-1.4\nStudyReg Phase 2D Test\n"
    pdf.write_bytes(content)
    good_hash = hashlib.sha256(content).hexdigest()

    ok_reg = CorpusSourceRegistry(
        registry_name="hash-ok",
        registry_version="1.0",
        sources=[
            CorpusSourceRecord(
                **_base_source(
                    local_relative_path="raw/sample.pdf",
                    sha256_checksum=good_hash,
                    access_date=date(2026, 12, 25),
                    effective_from=date(2025, 1, 1),
                    cohort_applicability="WS 2025/26",
                )
            )
        ],
    )
    ok_report = validate_corpus_registry(ok_reg, corpus_root=tmp_path)
    assert ok_report.is_valid is True
    assert len(ok_report.warnings) == 0

    bad_reg = CorpusSourceRegistry(
        registry_name="hash-bad",
        registry_version="1.0",
        sources=[
            CorpusSourceRecord(
                **_base_source(
                    local_relative_path="raw/sample.pdf",
                    sha256_checksum="0" * 64,
                )
            )
        ],
    )
    bad_report = validate_corpus_registry(bad_reg, corpus_root=tmp_path)
    assert bad_report.is_valid is False
    assert any(e.code == "SHA256_MISMATCH" for e in bad_report.errors)


def test_corpus_source_mapping_and_cli_validate_corpus(tmp_path: Path) -> None:
    mapping = CorpusSourceMapping(
        source_id="htw-apo-2025",
        institution_id=uuid.uuid4(),
        study_program_id=None,
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
    )
    assert mapping.source_id == "htw-apo-2025"

    assert (
        eval_cli_main(
            [
                "validate-corpus",
                "--registry",
                "eval/corpus/source_registry.template.json",
            ]
        )
        == 0
    )

    bad_file = tmp_path / "bad_registry.json"
    bad_file.write_text(
        json.dumps(
            {
                "registry_name": "bad",
                "registry_version": "1.0",
                "sources": [_base_source(source_id="s1"), _base_source(source_id="s1")],
            }
        ),
        encoding="utf-8",
    )
    assert eval_cli_main(["validate-corpus", "--registry", str(bad_file)]) == 1


def test_subgroup_breakdowns_and_execution_disclosure(tmp_path: Path) -> None:
    inst = uuid.uuid4()
    prog = uuid.uuid4()
    cases = [
        GoldenEvaluationCase(
            case_id="c-de",
            language="de",
            question="Frage auf Deutsch?",
            study_program_id=prog,
            institution_id=inst,
            answerability="answerable",
            expected_answer_facts=["30 ECTS"],
            annotation_provenance="human-reviewed:test",
        ),
        GoldenEvaluationCase(
            case_id="c-en-auth",
            language="en",
            question="Unauthorized question?",
            study_program_id=uuid.uuid4(),
            institution_id=uuid.uuid4(),
            answerability="unanswerable",
            expect_access_denied=True,
            expected_abstention_reason="authorization_denied",
            annotation_provenance="gold-verified:test",
        ),
    ]
    dataset = GoldenDataset(
        dataset_name="subgroup-test",
        dataset_version="2d.1",
        is_synthetic_example=True,
        cases=cases,
    )
    ret_cases = [
        RetrievalCaseResult(
            case_id="c-de",
            language="de",
            mode="hybrid_rrf_rerank",
            recall_at_1=1.0,
            recall_at_3=1.0,
            recall_at_5=1.0,
            precision_at_5=0.2,
            mrr=1.0,
            ndcg_at_5=1.0,
            latency_ms=3.0,
            candidate_count=1,
            fallback_triggered=False,
            cross_program_leakage=False,
        )
    ]
    qa_cases = [
        QACaseEvalResult(
            case_id="c-de",
            language="de",
            answerability="answerable",
            abstained=False,
            abstention_reason=None,
            access_denied=False,
            citation_matched=True,
            faithful=True,
            abstention_correct=True,
            cross_program_leakage=False,
            latency_ms=4.0,
            citation_detail="OK",
            abstention_detail="OK",
            missing_facts=(),
        ),
        QACaseEvalResult(
            case_id="c-en-auth",
            language="en",
            answerability="unanswerable",
            abstained=True,
            abstention_reason="authorization_denied",
            access_denied=True,
            citation_matched=True,
            faithful=True,
            abstention_correct=True,
            cross_program_leakage=False,
            latency_ms=1.0,
            citation_detail="OK",
            abstention_detail="OK",
            missing_facts=(),
        ),
    ]
    subgroups = compute_subgroup_breakdowns(
        dataset=dataset, retrieval_cases=ret_cases, qa_cases=qa_cases
    )
    assert set(subgroups["language"]) == {"de", "en"}
    assert "authorization_boundary" in subgroups["case_type"]
    assert subgroups["language"]["de"]["mean_recall_at_5"] == 1.0
    assert subgroups["language"]["en"]["safe_abstention_rate"] == 1.0

    report = build_evaluation_report(
        run_id="phase2d-subgroup-test",
        dataset=dataset,
        dataset_fingerprint="abc",
        providers={
            "embedding": "mock:mock-e5",
            "reranker": "mock:mock-reranker",
            "answer_provider": "mock:mock-answer",
        },
        retrieval_cases=ret_cases,
        qa_cases=qa_cases,
        real_inference_active=False,
        corpus_version="0.1.0-template",
    )
    assert report.execution_disclosure["data_source"] == "synthetic_example"
    assert report.execution_disclosure["embedding_mode"] == "mock"
    assert report.execution_disclosure["reranker_mode"] == "mock"
    assert report.execution_disclosure["answer_generation_mode"] == "mock"
    _, md_path = write_evaluation_report(report, tmp_path)
    md_text = md_path.read_text(encoding="utf-8")
    assert "## Subgroup Breakdowns" in md_text
    assert "Execution Disclosure" in md_text
