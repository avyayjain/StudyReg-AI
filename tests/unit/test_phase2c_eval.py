"""Unit tests for Phase 2C golden dataset, metrics, readiness, reporting, and CLI."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from studyreg.eval import (
    GoldenDataset,
    GoldenEvaluationCase,
    build_evaluation_report,
    compute_dataset_fingerprint,
    evaluate_quality_gates,
    inspect_runtime_readiness,
    load_and_render_report,
    load_golden_dataset,
    write_evaluation_report,
)
from studyreg.eval.__main__ import main as eval_cli_main
from studyreg.eval.dataset import ExpectedPageRange
from studyreg.eval.metrics import (
    evaluate_abstention,
    evaluate_citation_match,
    evaluate_faithfulness,
    match_relevant_candidate_ids,
    mean_reciprocal_rank,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
)
from studyreg.eval.qa_runner import QAEvalSummary
from studyreg.eval.resources import capture_resource_snapshot
from studyreg.eval.retrieval_runner import RetrievalModeSummary
from studyreg.qa.schemas import QACitation


def _sample_case(
    *,
    case_id: str = "case-01",
    answerability: str = "answerable",
    expected_abstention_reason: str | None = None,
) -> GoldenEvaluationCase:
    return GoldenEvaluationCase(
        case_id=case_id,
        language="de",
        question="Wie viele Versuche gibt es nach § 14 Abs. 2?",
        study_program_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        institution_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        regulation_version_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
        effective_on=date(2026, 4, 1),
        answerability=answerability,  # type: ignore[arg-type]
        expected_answer_facts=["drei Prüfungsversuche", "§ 14 Abs. 2"],
        expected_regulation_ids=[uuid.UUID("44444444-4444-4444-4444-444444444444")],
        expected_version_ids=[uuid.UUID("33333333-3333-3333-3333-333333333333")],
        expected_source_document_ids=[uuid.UUID("55555555-5555-5555-5555-555555555555")],
        expected_section_identifiers=["§ 14 Abs. 2"],
        expected_page_ranges=[ExpectedPageRange(page_start=5, page_end=6)],
        expected_chunk_ids=[uuid.UUID("77777777-7777-7777-7777-777777777777")],
        expected_abstention_reason=expected_abstention_reason,
        annotation_provenance="unit-test-synthetic",
    )


def test_synthetic_example_dataset_validates_and_fingerprints_deterministically() -> None:
    ds1, fp1 = load_golden_dataset(Path("eval/examples"))
    ds2, fp2 = load_golden_dataset(Path("eval/examples/synthetic_golden_dataset.json"))
    assert ds1.is_synthetic_example is True
    assert len(ds1.cases) >= 3
    assert fp1 == fp2
    assert len(fp1) == 64


def test_dataset_validation_rejects_duplicate_ids_and_missing_abstention_reason(
    tmp_path: Path,
) -> None:
    bad_duplicate = {
        "dataset_name": "unit-dup",
        "dataset_version": "2c.1",
        "is_synthetic_example": True,
        "cases": [
            {
                "case_id": "dup-1",
                "language": "de",
                "question": "Frage 1?",
                "study_program_id": str(uuid.uuid4()),
                "institution_id": str(uuid.uuid4()),
                "answerability": "answerable",
                "expected_answer_facts": ["Fakt 1"],
                "annotation_provenance": "unit-test",
            },
            {
                "case_id": "dup-1",
                "language": "en",
                "question": "Question 2?",
                "study_program_id": str(uuid.uuid4()),
                "institution_id": str(uuid.uuid4()),
                "answerability": "answerable",
                "expected_answer_facts": ["Fact 2"],
                "annotation_provenance": "unit-test",
            },
        ],
    }
    p = tmp_path / "dup.json"
    p.write_text(json.dumps(bad_duplicate), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate case_id"):
        load_golden_dataset(p)

    bad_unanswerable = {
        "dataset_name": "unit-unans",
        "dataset_version": "2c.1",
        "is_synthetic_example": True,
        "cases": [
            {
                "case_id": "unans-1",
                "language": "en",
                "question": "Unsupported?",
                "study_program_id": str(uuid.uuid4()),
                "institution_id": str(uuid.uuid4()),
                "answerability": "unanswerable",
                "annotation_provenance": "unit-test",
            }
        ],
    }
    p2 = tmp_path / "unans.json"
    p2.write_text(json.dumps(bad_unanswerable), encoding="utf-8")
    with pytest.raises(ValueError, match="expected_abstention_reason"):
        load_golden_dataset(p2)


def test_ir_metrics_and_percentile_calculations() -> None:
    ranked = ["c2", "c1", "c3", "c4", "c5"]
    relevant = {"c1", "c4"}
    assert recall_at_k(ranked, relevant, 1) == 0.0
    assert recall_at_k(ranked, relevant, 3) == 0.5
    assert recall_at_k(ranked, relevant, 5) == 1.0
    assert precision_at_k(ranked, relevant, 5) == pytest.approx(0.4)
    assert mean_reciprocal_rank(ranked, relevant) == pytest.approx(0.5)
    assert 0.0 < ndcg_at_k(ranked, relevant, 5) < 1.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 50.0) == pytest.approx(25.0)
    assert percentile([10.0, 20.0, 30.0, 40.0], 95.0) == pytest.approx(38.5)


def test_citation_match_faithfulness_and_abstention_metrics() -> None:
    case = _sample_case()
    good_cit = QACitation(
        chunk_id=uuid.UUID("77777777-7777-7777-7777-777777777777"),
        source_document_id=uuid.UUID("55555555-5555-5555-5555-555555555555"),
        regulation_id=uuid.UUID("44444444-4444-4444-4444-444444444444"),
        regulation_version_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
        section_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
        page_start=5,
        page_end=5,
        language="de",
        excerpt="Nach § 14 Abs. 2 sind drei Prüfungsversuche zulässig.",
        rrf_score=0.03,
        rerank_score=0.9,
    )
    cit_res = evaluate_citation_match(case, [good_cit])
    assert cit_res.matched is True

    wrong_page_cit = replace(good_cit, page_start=9, page_end=9)
    cit_bad = evaluate_citation_match(case, [wrong_page_cit])
    assert cit_bad.matched is False
    assert "page_range" in cit_bad.detail

    faith_res = evaluate_faithfulness(
        case,
        answer="Nach § 14 Abs. 2 sind drei Prüfungsversuche vorgesehen.",
        evidence_texts=[good_cit.excerpt],
    )
    assert faith_res.faithful is True
    assert faith_res.missing_required_facts == ()

    faith_bad = evaluate_faithfulness(
        case,
        answer="Es gibt eine ungenannte Regelung.",
        evidence_texts=[good_cit.excerpt],
    )
    assert faith_bad.faithful is False
    assert len(faith_bad.missing_required_facts) == 2

    unans_case = _sample_case(
        case_id="unans-1",
        answerability="unanswerable",
        expected_abstention_reason="insufficient_evidence",
    )
    ab_ok = evaluate_abstention(
        unans_case, abstained=True, abstention_reason="insufficient_evidence"
    )
    assert ab_ok.correct is True
    ab_wrong = evaluate_abstention(
        unans_case, abstained=True, abstention_reason="conflicting_evidence"
    )
    assert ab_wrong.correct is False


def test_match_relevant_candidate_ids() -> None:
    case = _sample_case()
    assert (
        match_relevant_candidate_ids(
            case,
            candidate_chunk_id=uuid.UUID("77777777-7777-7777-7777-777777777777"),
            candidate_regulation_id=uuid.UUID("44444444-4444-4444-4444-444444444444"),
            candidate_version_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
            candidate_document_id=uuid.UUID("55555555-5555-5555-5555-555555555555"),
            candidate_page_start=5,
            candidate_page_end=5,
        )
        is True
    )
    assert (
        match_relevant_candidate_ids(
            case,
            candidate_chunk_id=uuid.UUID("99999999-9999-9999-9999-999999999999"),
            candidate_regulation_id=uuid.UUID("44444444-4444-4444-4444-444444444444"),
            candidate_version_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
            candidate_document_id=uuid.UUID("55555555-5555-5555-5555-555555555555"),
            candidate_page_start=5,
            candidate_page_end=5,
        )
        is False
    )


def test_resource_snapshot_and_runtime_readiness() -> None:
    snap = capture_resource_snapshot()
    assert snap.rss_mb >= 0.0
    rows = inspect_runtime_readiness()
    assert [r.component for r in rows] == ["Embedding", "Reranker", "Answer generation"]
    assert all(r.tested_with_real_inference is False for r in rows)


def test_reporting_marks_synthetic_runs_not_run_and_is_reproducible(tmp_path: Path) -> None:
    case = _sample_case()
    dataset = GoldenDataset(
        dataset_name="unit-synth",
        dataset_version="2c.1",
        is_synthetic_example=True,
        cases=[case],
    )
    fp = compute_dataset_fingerprint(dataset)
    ret_summary = RetrievalModeSummary(
        mode="hybrid_rrf_rerank",
        evaluated_cases=1,
        skipped_cases=0,
        recall_at_1=1.0,
        recall_at_3=1.0,
        recall_at_5=1.0,
        precision_at_5=0.2,
        mrr=1.0,
        ndcg_at_5=1.0,
        latency_p50_ms=4.0,
        latency_p95_ms=4.0,
        mean_candidate_count=1.0,
        fallback_rate=0.0,
        cross_program_leakage_rate=0.0,
        peak_rss_mb=50.0,
        gpu_available=False,
        model_cache_disk_mb=0.0,
    )
    qa_summary = QAEvalSummary(
        total_cases=1,
        answerable_cases=1,
        unanswerable_cases=0,
        citation_match_rate=1.0,
        faithfulness_rate=1.0,
        safe_abstention_rate=1.0,
        cross_program_leakage_rate=0.0,
        latency_p50_ms=5.0,
        latency_p95_ms=5.0,
        peak_rss_mb=50.0,
    )
    report = build_evaluation_report(
        run_id="unit-run-1",
        dataset=dataset,
        dataset_fingerprint=fp,
        retrieval_summaries=[ret_summary],
        qa_summary=qa_summary,
        runtime_readiness=inspect_runtime_readiness(),
        real_inference_active=False,
    )
    assert all(g["status"] == "NOT_RUN" for g in report.gates)
    json_path, md_path = write_evaluation_report(report, tmp_path)
    assert json_path.exists() and md_path.exists()
    # Ensure raw question text is NOT written into report artifacts
    assert case.question not in json_path.read_text(encoding="utf-8")
    assert case.question not in md_path.read_text(encoding="utf-8")

    # Re-render via load_and_render_report
    _, md_path2 = load_and_render_report("unit-run-1", tmp_path)
    assert md_path2.read_text(encoding="utf-8") == md_path.read_text(encoding="utf-8")

    # Real non-synthetic dataset + real_inference_active=True computes PASS
    real_ds = GoldenDataset(
        dataset_name="unit-real", dataset_version="2c.1", is_synthetic_example=False, cases=[case]
    )
    gates, _ = evaluate_quality_gates(
        dataset=real_ds,
        retrieval_summaries=[ret_summary],
        qa_summary=qa_summary,
        real_inference_active=True,
    )
    assert all(g.status == "PASS" for g in gates)


def test_cli_validate_readiness_and_report_commands(tmp_path: Path) -> None:
    assert eval_cli_main(["validate-dataset", "--dataset-dir", "eval/examples"]) == 0
    assert (
        eval_cli_main(
            [
                "runtime-readiness",
                "--output-dir",
                str(tmp_path),
                "--run-id",
                "cli-ready",
            ]
        )
        == 0
    )
    assert (tmp_path / "cli-ready" / "report.json").exists()
    assert eval_cli_main(["report", "--run-id", "cli-ready", "--output-dir", str(tmp_path)]) == 0
