"""Machine-readable JSON and human-readable Markdown evaluation reporting."""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from studyreg.eval.dataset import GoldenDataset
from studyreg.eval.qa_runner import QACaseEvalResult, QAEvalSummary
from studyreg.eval.readiness import ComponentReadinessRow
from studyreg.eval.retrieval_runner import RetrievalCaseResult, RetrievalModeSummary

GateStatus = Literal["PASS", "FAIL", "NOT_RUN"]

RECALL_AT_5_TARGET = 0.88
CITATION_MATCH_TARGET = 0.92
FAITHFULNESS_TARGET = 0.95
SAFE_ABSTENTION_TARGET = 0.95
LEAKAGE_TARGET = 0.0


@dataclass(frozen=True, slots=True)
class QualityGateResult:
    """Acceptance gate outcome with explicit NOT_RUN support."""

    gate_name: str
    metric: str
    threshold: str
    observed_value: float | None
    status: GateStatus
    reason: str


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    """Complete reproducible Phase 2C evaluation artifact."""

    run_id: str
    timestamp_utc: str
    git_commit_sha: str
    python_version: str
    platform: str
    dataset_version: str
    dataset_fingerprint: str
    is_synthetic_example: bool
    providers: dict[str, str]
    configuration: dict[str, Any]
    retrieval_summaries: list[dict[str, Any]]
    qa_summary: dict[str, Any] | None
    runtime_readiness: list[dict[str, Any]]
    gates: list[dict[str, Any]]
    failures: list[str]
    skipped_cases: list[str]
    missing_prerequisites: list[str]


def get_git_commit_sha(repo_root: Path | None = None) -> str:
    """Return current HEAD commit SHA, or 'unknown' if unavailable."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root) if repo_root else None,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def _select_primary_retrieval_summary(
    summaries: list[RetrievalModeSummary],
) -> RetrievalModeSummary | None:
    for mode in ("hybrid_rrf_rerank", "hybrid_rrf", "vector_only", "bm25_only"):
        for s in summaries:
            if s.mode == mode:
                return s
    return summaries[0] if summaries else None


def evaluate_quality_gates(
    *,
    dataset: GoldenDataset | None,
    retrieval_summaries: list[RetrievalModeSummary],
    qa_summary: QAEvalSummary | None,
    real_inference_active: bool = False,
) -> tuple[list[QualityGateResult], list[str]]:
    """Evaluate acceptance gates without claiming real RAG pass on synthetic/mock runs."""
    missing: list[str] = []
    if dataset is None:
        missing.append("No golden dataset evaluated.")
    elif dataset.is_synthetic_example:
        missing.append(
            "Dataset is a synthetic example (is_synthetic_example=true); "
            "representative annotated university regulation dataset required."
        )
    if not real_inference_active:
        missing.append(
            "Real local embedding, reranking, and answer-generation inference is not active "
            "(missing ML dependencies and/or local model weights)."
        )

    non_real_reason = "; ".join(missing) if missing else ""
    primary_ret = _select_primary_retrieval_summary(retrieval_summaries)

    gates: list[QualityGateResult] = []

    def _gate_or_not_run(
        *,
        gate_name: str,
        metric: str,
        threshold: str,
        observed: float | None,
        passed: bool,
        run_reason: str,
    ) -> QualityGateResult:
        if non_real_reason:
            return QualityGateResult(
                gate_name=gate_name,
                metric=metric,
                threshold=threshold,
                observed_value=observed,
                status="NOT_RUN",
                reason=non_real_reason,
            )
        if observed is None:
            return QualityGateResult(
                gate_name=gate_name,
                metric=metric,
                threshold=threshold,
                observed_value=None,
                status="NOT_RUN",
                reason="Metric was not executed in this run.",
            )
        return QualityGateResult(
            gate_name=gate_name,
            metric=metric,
            threshold=threshold,
            observed_value=observed,
            status="PASS" if passed else "FAIL",
            reason=run_reason,
        )

    ret_r5 = primary_ret.recall_at_5 if primary_ret else None
    gates.append(
        _gate_or_not_run(
            gate_name="Retrieval Recall@5",
            metric="recall_at_5",
            threshold=">= 0.88",
            observed=ret_r5,
            passed=(ret_r5 is not None and ret_r5 >= RECALL_AT_5_TARGET),
            run_reason=f"Evaluated on {primary_ret.mode if primary_ret else 'none'}.",
        )
    )
    cit_rate = qa_summary.citation_match_rate if qa_summary else None
    gates.append(
        _gate_or_not_run(
            gate_name="Citation Match",
            metric="citation_match_rate",
            threshold=">= 0.92",
            observed=cit_rate,
            passed=(cit_rate is not None and cit_rate >= CITATION_MATCH_TARGET),
            run_reason="Evaluated against gold regulation/version/document/section/page.",
        )
    )
    faith_rate = qa_summary.faithfulness_rate if qa_summary else None
    gates.append(
        _gate_or_not_run(
            gate_name="Answer Faithfulness",
            metric="faithfulness_rate",
            threshold=">= 0.95",
            observed=faith_rate,
            passed=(faith_rate is not None and faith_rate >= FAITHFULNESS_TARGET),
            run_reason="Deterministic evidence-grounding and required-fact check.",
        )
    )
    abst_rate = qa_summary.safe_abstention_rate if qa_summary else None
    gates.append(
        _gate_or_not_run(
            gate_name="Safe Abstention",
            metric="safe_abstention_rate",
            threshold=">= 0.95",
            observed=abst_rate,
            passed=(abst_rate is not None and abst_rate >= SAFE_ABSTENTION_TARGET),
            run_reason="Evaluated against expected answerability and abstention_reason.",
        )
    )

    leakage_obs: float | None = None
    if qa_summary is not None and primary_ret is not None:
        leakage_obs = max(
            qa_summary.cross_program_leakage_rate, primary_ret.cross_program_leakage_rate
        )
    elif qa_summary is not None:
        leakage_obs = qa_summary.cross_program_leakage_rate
    elif primary_ret is not None:
        leakage_obs = primary_ret.cross_program_leakage_rate

    gates.append(
        _gate_or_not_run(
            gate_name="Cross-Program Leakage",
            metric="cross_program_leakage_rate",
            threshold="== 0.00",
            observed=leakage_obs,
            passed=(leakage_obs is not None and leakage_obs <= LEAKAGE_TARGET),
            run_reason="SQL-side scope filtering and cross-reference authorization.",
        )
    )

    return gates, missing


def build_evaluation_report(
    *,
    run_id: str | None = None,
    dataset: GoldenDataset | None = None,
    dataset_fingerprint: str = "none",
    providers: dict[str, str] | None = None,
    configuration: dict[str, Any] | None = None,
    retrieval_summaries: list[RetrievalModeSummary] | None = None,
    retrieval_cases: list[RetrievalCaseResult] | None = None,
    qa_summary: QAEvalSummary | None = None,
    qa_cases: list[QACaseEvalResult] | None = None,
    runtime_readiness: list[ComponentReadinessRow] | None = None,
    real_inference_active: bool = False,
) -> EvaluationReport:
    """Assemble an EvaluationReport free of raw questions or private document text."""
    resolved_run_id = run_id or uuid.uuid4().hex[:12]
    ret_summaries = retrieval_summaries or []
    readiness_rows = runtime_readiness or []

    gates, missing = evaluate_quality_gates(
        dataset=dataset,
        retrieval_summaries=ret_summaries,
        qa_summary=qa_summary,
        real_inference_active=real_inference_active,
    )

    failures: list[str] = []
    skipped: list[str] = []
    for rc in retrieval_cases or []:
        if rc.error:
            failures.append(f"retrieval[{rc.mode}] {rc.case_id}: {rc.error}")
        if rc.cross_program_leakage:
            failures.append(f"retrieval[{rc.mode}] {rc.case_id}: cross_program_leakage")
    for qc in qa_cases or []:
        if qc.cross_program_leakage:
            failures.append(f"qa {qc.case_id}: cross_program_leakage")
        if qc.answerability == "answerable" and not qc.citation_matched:
            failures.append(f"qa {qc.case_id}: citation_mismatch ({qc.citation_detail})")
        if qc.answerability == "unanswerable" and not qc.abstention_correct:
            failures.append(f"qa {qc.case_id}: abstention_mismatch ({qc.abstention_detail})")

    if dataset is not None and ret_summaries:
        unanswerable_count = sum(1 for c in dataset.cases if c.answerability == "unanswerable")
        if unanswerable_count > 0:
            skipped.append(
                f"retrieval modes skipped {unanswerable_count} unanswerable case(s) "
                "(evaluated in Q&A safe-abstention suite)."
            )

    return EvaluationReport(
        run_id=resolved_run_id,
        timestamp_utc=datetime.now(UTC).isoformat(),
        git_commit_sha=get_git_commit_sha(),
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        dataset_version=dataset.dataset_version if dataset else "none",
        dataset_fingerprint=dataset_fingerprint,
        is_synthetic_example=dataset.is_synthetic_example if dataset else True,
        providers=providers or {},
        configuration=configuration or {},
        retrieval_summaries=[asdict(s) for s in ret_summaries],
        qa_summary=asdict(qa_summary) if qa_summary is not None else None,
        runtime_readiness=[asdict(r) for r in readiness_rows],
        gates=[asdict(g) for g in gates],
        failures=failures,
        skipped_cases=skipped,
        missing_prerequisites=missing,
    )


def render_markdown_report(report: EvaluationReport) -> str:
    """Render deterministic human-readable Markdown report from EvaluationReport."""
    lines: list[str] = [
        f"# StudyReg AI Evaluation Report (`{report.run_id}`)",
        "",
        "## Run Metadata",
        "",
        f"- **Timestamp (UTC):** `{report.timestamp_utc}`",
        f"- **Git Commit SHA:** `{report.git_commit_sha}`",
        f"- **Python Version:** `{report.python_version}`",
        f"- **Platform:** `{report.platform}`",
        f"- **Dataset Version:** `{report.dataset_version}`",
        f"- **Dataset Fingerprint (SHA-256):** `{report.dataset_fingerprint}`",
        f"- **Synthetic Example Dataset:** `{report.is_synthetic_example}`",
        "",
        "## Providers & Configuration",
        "",
        f"- **Providers:** `{json.dumps(report.providers, sort_keys=True)}`",
        f"- **Configuration:** `{json.dumps(report.configuration, sort_keys=True)}`",
        "",
        "## Acceptance Gates",
        "",
        "| Gate | Threshold | Observed | Status | Reason |",
        "| --- | --- | --- | --- | --- |",
    ]
    for g in report.gates:
        obs = f"{g['observed_value']:.4f}" if g["observed_value"] is not None else "N/A"
        lines.append(
            f"| {g['gate_name']} | {g['threshold']} | {obs} | **{g['status']}** | {g['reason']} |"
        )

    if report.retrieval_summaries:
        lines.extend(
            [
                "",
                "## Retrieval Evaluation",
                "",
                "| Mode | Cases | R@1 | R@3 | R@5 | P@5 | MRR | nDCG@5 | "
                "p50 ms | p95 ms | Fallback | Leakage | RSS MB |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
                "---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for s in report.retrieval_summaries:
            lines.append(
                f"| `{s['mode']}` | {s['evaluated_cases']} | {s['recall_at_1']:.3f} | "
                f"{s['recall_at_3']:.3f} | {s['recall_at_5']:.3f} | {s['precision_at_5']:.3f} | "
                f"{s['mrr']:.3f} | {s['ndcg_at_5']:.3f} | {s['latency_p50_ms']:.2f} | "
                f"{s['latency_p95_ms']:.2f} | {s['fallback_rate']:.3f} | "
                f"{s['cross_program_leakage_rate']:.3f} | {s['peak_rss_mb']:.1f} |"
            )

    if report.qa_summary is not None:
        q = report.qa_summary
        lines.extend(
            [
                "",
                "## Answer Quality Evaluation",
                "",
                f"- **Total Cases:** {q['total_cases']} "
                f"(Answerable: {q['answerable_cases']}, Unanswerable: {q['unanswerable_cases']})",
                f"- **Citation Match Rate:** {q['citation_match_rate']:.4f}",
                f"- **Faithfulness Rate:** {q['faithfulness_rate']:.4f}",
                f"- **Safe Abstention Rate:** {q['safe_abstention_rate']:.4f}",
                f"- **Cross-Program Leakage Rate:** {q['cross_program_leakage_rate']:.4f}",
                f"- **Latency (p50 / p95):** {q['latency_p50_ms']:.2f} ms / "
                f"{q['latency_p95_ms']:.2f} ms",
                f"- **Peak RSS:** {q['peak_rss_mb']:.1f} MB",
            ]
        )

    if report.runtime_readiness:
        lines.extend(
            [
                "",
                "## Model Runtime Readiness",
                "",
                "| Component | Existing Implementation | Runtime Deps | "
                "Model Files | Tested Real Inference | Notes |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for r in report.runtime_readiness:
            lines.append(
                f"| {r['component']} | `{r['existing_implementation']}` | "
                f"{r['runtime_dependencies_available']} | {r['model_files_available']} | "
                f"{r['tested_with_real_inference']} | {r['notes']} |"
            )

    if report.missing_prerequisites:
        lines.extend(["", "## Missing Prerequisites", ""])
        lines.extend(f"- {item}" for item in report.missing_prerequisites)

    if report.failures:
        lines.extend(["", "## Case Failures", ""])
        lines.extend(f"- {item}" for item in report.failures)

    if report.skipped_cases:
        lines.extend(["", "## Skipped Cases", ""])
        lines.extend(f"- {item}" for item in report.skipped_cases)

    lines.append("")
    return "\n".join(lines)


def write_evaluation_report(report: EvaluationReport, output_dir: Path) -> tuple[Path, Path]:
    """Write report.json and report.md under output_dir/<run_id>/."""
    run_dir = output_dir / report.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    json_path = run_dir / "report.json"
    md_path = run_dir / "report.md"
    json_path.write_text(json.dumps(asdict(report), indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def load_and_render_report(run_id: str, output_root: Path) -> tuple[Path, Path]:
    """Load an existing report.json for run_id and re-render report.md."""
    run_dir = output_root / run_id
    json_path = run_dir / "report.json"
    if not json_path.exists():
        raise FileNotFoundError(f"Evaluation report JSON not found: {json_path}")
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    report = EvaluationReport(**raw)
    md_path = run_dir / "report.md"
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path
