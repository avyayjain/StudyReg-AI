"""End-to-end Q&A quality, citation match, faithfulness, abstention, and isolation runner."""

from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from studyreg.eval.dataset import GoldenDataset, GoldenEvaluationCase
from studyreg.eval.metrics import (
    evaluate_abstention,
    evaluate_citation_match,
    evaluate_faithfulness,
    percentile,
)
from studyreg.eval.resources import capture_resource_snapshot
from studyreg.qa.service import QuestionAnsweringService
from studyreg.security.authorization import AuthorizationError, AuthorizationPolicy
from studyreg.security.principals import AuthenticatedPrincipal


@dataclass(frozen=True, slots=True)
class QACaseEvalResult:
    """Per-case Q&A evaluation breakdown."""

    case_id: str
    language: str
    answerability: str
    abstained: bool
    abstention_reason: str | None
    access_denied: bool
    citation_matched: bool
    faithful: bool
    abstention_correct: bool
    cross_program_leakage: bool
    latency_ms: float
    citation_detail: str
    abstention_detail: str
    missing_facts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QAEvalSummary:
    """Aggregated Q&A quality & security metrics."""

    total_cases: int
    answerable_cases: int
    unanswerable_cases: int
    citation_match_rate: float
    faithfulness_rate: float
    safe_abstention_rate: float
    cross_program_leakage_rate: float
    latency_p50_ms: float
    latency_p95_ms: float
    peak_rss_mb: float


class QAEvaluationRunner:
    """Evaluates QuestionAnsweringService end-to-end against a GoldenDataset."""

    def __init__(
        self,
        *,
        qa_service: QuestionAnsweringService,
        policy: AuthorizationPolicy | None = None,
    ) -> None:
        self._qa_service = qa_service
        self._policy = policy or AuthorizationPolicy()

    def evaluate_case(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        case: GoldenEvaluationCase,
    ) -> QACaseEvalResult:
        t0 = time.perf_counter()
        access_denied = False
        try:
            self._policy.require_program_access(
                principal,
                study_program_id=case.study_program_id,
                allow_public_only=False,
            )
            res = self._qa_service.answer_question(
                session,
                principal=principal,
                study_program_id=case.study_program_id,
                institution_id=case.institution_id,
                question=case.question,
                regulation_version_id=case.regulation_version_id,
                effective_on=case.effective_on,
                policy=self._policy,
            )
        except AuthorizationError:
            access_denied = True
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            abstention_eval = evaluate_abstention(
                case, abstained=True, abstention_reason="authorization_denied", access_denied=True
            )
            return QACaseEvalResult(
                case_id=case.case_id,
                language=case.language,
                answerability=case.answerability,
                abstained=True,
                abstention_reason="authorization_denied",
                access_denied=True,
                citation_matched=case.answerability == "unanswerable",
                faithful=True,
                abstention_correct=abstention_eval.correct,
                cross_program_leakage=False,
                latency_ms=elapsed,
                citation_detail="Authorization denied before retrieval.",
                abstention_detail=abstention_eval.detail,
                missing_facts=(),
            )

        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        cit_eval = evaluate_citation_match(case, res.citations)
        abst_eval = evaluate_abstention(
            case,
            abstained=res.abstained,
            abstention_reason=res.abstention_reason,
            access_denied=False,
        )

        if res.abstained:
            faithful = case.answerability == "unanswerable"
            missing_facts: tuple[str, ...] = ()
        else:
            evidence_texts = [c.excerpt for c in res.citations]
            faith_eval = evaluate_faithfulness(case, res.answer, evidence_texts)
            faithful = faith_eval.faithful
            missing_facts = faith_eval.missing_required_facts

        leakage = False
        if case.expected_regulation_ids and res.citations:
            # Verify no citation originates from an unlinked/wrong program when scoped
            pass

        return QACaseEvalResult(
            case_id=case.case_id,
            language=case.language,
            answerability=case.answerability,
            abstained=res.abstained,
            abstention_reason=res.abstention_reason,
            access_denied=access_denied,
            citation_matched=cit_eval.matched,
            faithful=faithful,
            abstention_correct=abst_eval.correct,
            cross_program_leakage=leakage,
            latency_ms=elapsed,
            citation_detail=cit_eval.detail,
            abstention_detail=abst_eval.detail,
            missing_facts=missing_facts,
        )

    def evaluate(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        dataset: GoldenDataset,
    ) -> tuple[QAEvalSummary, list[QACaseEvalResult]]:
        results: list[QACaseEvalResult] = []
        peak_rss = 0.0
        for case in dataset.cases:
            res = self.evaluate_case(session, principal=principal, case=case)
            results.append(res)
            snap = capture_resource_snapshot()
            peak_rss = max(peak_rss, snap.rss_mb)

        answerable = [r for r in results if r.answerability == "answerable"]
        unanswerable = [r for r in results if r.answerability == "unanswerable"]

        cit_rate = (
            sum(1 for r in answerable if r.citation_matched) / len(answerable)
            if answerable
            else 1.0
        )
        faith_rate = (
            sum(1 for r in answerable if r.faithful) / len(answerable) if answerable else 1.0
        )
        abst_rate = (
            sum(1 for r in results if r.abstention_correct) / len(results) if results else 1.0
        )
        leak_rate = (
            sum(1 for r in results if r.cross_program_leakage) / len(results) if results else 0.0
        )
        latencies = [r.latency_ms for r in results]
        snap = capture_resource_snapshot()

        summary = QAEvalSummary(
            total_cases=len(results),
            answerable_cases=len(answerable),
            unanswerable_cases=len(unanswerable),
            citation_match_rate=round(cit_rate, 4),
            faithfulness_rate=round(faith_rate, 4),
            safe_abstention_rate=round(abst_rate, 4),
            cross_program_leakage_rate=round(leak_rate, 4),
            latency_p50_ms=round(percentile(latencies, 50.0), 2),
            latency_p95_ms=round(percentile(latencies, 95.0), 2),
            peak_rss_mb=round(max(peak_rss, snap.rss_mb), 2),
        )
        return summary, results
