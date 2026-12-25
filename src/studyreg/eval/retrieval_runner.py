"""Reproducible retrieval evaluation runner across BM25, Vector, RRF, and Rerank modes."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.orm import Session

from studyreg.eval.dataset import GoldenDataset, GoldenEvaluationCase
from studyreg.eval.metrics import (
    match_relevant_candidate_ids,
    mean_reciprocal_rank,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
)
from studyreg.eval.resources import capture_resource_snapshot
from studyreg.providers.embeddings.base import EmbeddingProvider
from studyreg.retrieval.base import (
    LexicalBM25RetrieverProvider,
    VectorRetrieverProvider,
)
from studyreg.retrieval.hybrid import HybridRetriever, reciprocal_rank_fusion
from studyreg.retrieval.rerank.base import CrossEncoderRerankerProvider
from studyreg.retrieval.scope import build_retrieval_scope
from studyreg.security.authorization import AuthorizationError, AuthorizationPolicy
from studyreg.security.principals import AuthenticatedPrincipal

RetrievalEvalMode = Literal["bm25_only", "vector_only", "hybrid_rrf", "hybrid_rrf_rerank"]
ALL_RETRIEVAL_MODES: tuple[RetrievalEvalMode, ...] = (
    "bm25_only",
    "vector_only",
    "hybrid_rrf",
    "hybrid_rrf_rerank",
)


@dataclass(frozen=True, slots=True)
class RetrievalCaseResult:
    """Per-case retrieval outcome for one retrieval mode."""

    case_id: str
    language: str
    mode: RetrievalEvalMode
    recall_at_1: float
    recall_at_3: float
    recall_at_5: float
    precision_at_5: float
    mrr: float
    ndcg_at_5: float
    latency_ms: float
    candidate_count: int
    fallback_triggered: bool
    cross_program_leakage: bool
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RetrievalModeSummary:
    """Aggregated retrieval metrics across answerable cases for one mode."""

    mode: RetrievalEvalMode
    evaluated_cases: int
    skipped_cases: int
    recall_at_1: float
    recall_at_3: float
    recall_at_5: float
    precision_at_5: float
    mrr: float
    ndcg_at_5: float
    latency_p50_ms: float
    latency_p95_ms: float
    mean_candidate_count: float
    fallback_rate: float
    cross_program_leakage_rate: float
    peak_rss_mb: float
    gpu_available: bool
    model_cache_disk_mb: float


class RetrievalEvaluationRunner:
    """Executes production-scoped retrieval across 4 modes without bypassing SQL filters."""

    def __init__(
        self,
        *,
        embedding_provider: EmbeddingProvider,
        bm25_retriever: LexicalBM25RetrieverProvider,
        vector_retriever: VectorRetrieverProvider,
        reranker: CrossEncoderRerankerProvider | None = None,
        policy: AuthorizationPolicy | None = None,
        rrf_k: int = 60,
        bm25_top_k: int = 20,
        vector_top_k: int = 20,
        rerank_candidate_limit: int = 20,
        final_top_k: int = 5,
        reranker_timeout_seconds: float = 5.0,
        model_cache_dir: Path | None = None,
    ) -> None:
        self._embedding = embedding_provider
        self._bm25 = bm25_retriever
        self._vector = vector_retriever
        self._reranker = reranker
        self._policy = policy or AuthorizationPolicy()
        self._rrf_k = rrf_k
        self._bm25_top_k = bm25_top_k
        self._vector_top_k = vector_top_k
        self._rerank_candidate_limit = rerank_candidate_limit
        self._final_top_k = final_top_k
        self._reranker_timeout = reranker_timeout_seconds
        self._model_cache_dir = model_cache_dir

    def _run_mode_for_case(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        case: GoldenEvaluationCase,
        mode: RetrievalEvalMode,
    ) -> RetrievalCaseResult:
        t0 = time.perf_counter()
        try:
            scope = build_retrieval_scope(
                principal,
                session=session,
                study_program_id=case.study_program_id,
                institution_id=case.institution_id,
                regulation_version_id=case.regulation_version_id,
                effective_on=case.effective_on,
                policy=self._policy,
            )
        except AuthorizationError as exc:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return RetrievalCaseResult(
                case_id=case.case_id,
                language=case.language,
                mode=mode,
                recall_at_1=0.0,
                recall_at_3=0.0,
                recall_at_5=0.0,
                precision_at_5=0.0,
                mrr=0.0,
                ndcg_at_5=0.0,
                latency_ms=elapsed,
                candidate_count=0,
                fallback_triggered=False,
                cross_program_leakage=False,
                error=f"AuthorizationError: {exc.error_code or 'FORBIDDEN'}",
            )

        fallback_triggered = False
        rows: list[
            tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, int, int]
        ] = []

        if mode == "bm25_only":
            cands = self._bm25.search(
                session, query=case.question, scope=scope, top_k=self._final_top_k
            )
            rows = [
                (
                    c.chunk_id,
                    c.regulation_id,
                    c.regulation_version_id,
                    c.source_document_id,
                    c.study_program_id,
                    c.institution_id,
                    c.page_start,
                    c.page_end,
                )
                for c in cands
            ]
        elif mode == "vector_only":
            qvec = self._embedding.embed_query(case.question).vector
            cands = self._vector.search(
                session, query_vector=qvec, scope=scope, top_k=self._final_top_k
            )
            rows = [
                (
                    c.chunk_id,
                    c.regulation_id,
                    c.regulation_version_id,
                    c.source_document_id,
                    c.study_program_id,
                    c.institution_id,
                    c.page_start,
                    c.page_end,
                )
                for c in cands
            ]
        elif mode == "hybrid_rrf":
            qvec = self._embedding.embed_query(case.question).vector
            bm25_cands = self._bm25.search(
                session, query=case.question, scope=scope, top_k=self._bm25_top_k
            )
            vec_cands = self._vector.search(
                session, query_vector=qvec, scope=scope, top_k=self._vector_top_k
            )
            fused = reciprocal_rank_fusion(
                [("bm25", bm25_cands), ("vector", vec_cands)],
                rrf_k=self._rrf_k,
            )[: self._final_top_k]
            rows = [
                (
                    c.chunk_id,
                    c.regulation_id,
                    c.regulation_version_id,
                    c.source_document_id,
                    c.study_program_id,
                    c.institution_id,
                    c.page_start,
                    c.page_end,
                )
                for c in fused
            ]
        else:  # hybrid_rrf_rerank
            qvec = self._embedding.embed_query(case.question).vector
            hybrid = HybridRetriever(
                bm25_retriever=self._bm25,
                vector_retriever=self._vector,
                reranker=self._reranker,
                rrf_k=self._rrf_k,
                bm25_top_k=self._bm25_top_k,
                vector_top_k=self._vector_top_k,
                rerank_candidate_limit=self._rerank_candidate_limit,
                final_context_top_k=self._final_top_k,
                reranker_timeout_seconds=self._reranker_timeout,
            )
            res = hybrid.retrieve(session, query=case.question, query_vector=qvec, scope=scope)
            fallback_triggered = res.fallback_reason is not None
            rows = [
                (
                    c.chunk_id,
                    c.regulation_id,
                    c.regulation_version_id,
                    c.source_document_id,
                    c.study_program_id,
                    c.institution_id,
                    c.page_start,
                    c.page_end,
                )
                for c in res.candidates
            ]

        elapsed = (time.perf_counter() - t0) * 1000.0
        leakage = any(
            prog_id != case.study_program_id or inst_id != case.institution_id
            for _, _, _, _, prog_id, inst_id, _, _ in rows
        )

        retrieved_ids = [str(cid) for cid, *_ in rows]
        relevant_ids: set[str] = set()
        for cid, reg_id, ver_id, doc_id, _, _, p_start, p_end in rows:
            if match_relevant_candidate_ids(case, cid, reg_id, ver_id, doc_id, p_start, p_end):
                relevant_ids.add(str(cid))

        # When gold specifies explicit chunk IDs, measure recall against full gold set;
        # otherwise treat expected target criteria as 1 logical relevant target if not yet matched.
        if case.expected_chunk_ids:
            denom_ids = {str(cid) for cid in case.expected_chunk_ids}
        elif relevant_ids:
            denom_ids = relevant_ids
        else:
            denom_ids = {"__expected_target__"}

        return RetrievalCaseResult(
            case_id=case.case_id,
            language=case.language,
            mode=mode,
            recall_at_1=recall_at_k(retrieved_ids, denom_ids, 1),
            recall_at_3=recall_at_k(retrieved_ids, denom_ids, 3),
            recall_at_5=recall_at_k(retrieved_ids, denom_ids, 5),
            precision_at_5=precision_at_k(retrieved_ids, denom_ids, 5),
            mrr=mean_reciprocal_rank(retrieved_ids, denom_ids),
            ndcg_at_5=ndcg_at_k(retrieved_ids, denom_ids, 5),
            latency_ms=round(elapsed, 2),
            candidate_count=len(rows),
            fallback_triggered=fallback_triggered,
            cross_program_leakage=leakage,
        )

    def evaluate(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        dataset: GoldenDataset,
        modes: tuple[RetrievalEvalMode, ...] = ALL_RETRIEVAL_MODES,
    ) -> tuple[list[RetrievalModeSummary], list[RetrievalCaseResult]]:
        """Evaluate answerable cases across the requested retrieval modes."""
        answerable_cases = [c for c in dataset.cases if c.answerability == "answerable"]
        skipped_count = len(dataset.cases) - len(answerable_cases)

        all_results: list[RetrievalCaseResult] = []
        summaries: list[RetrievalModeSummary] = []

        for mode in modes:
            mode_results: list[RetrievalCaseResult] = []
            peak_rss = 0.0
            for case in answerable_cases:
                res = self._run_mode_for_case(session, principal=principal, case=case, mode=mode)
                mode_results.append(res)
                all_results.append(res)
                snap = capture_resource_snapshot(model_cache_dir=self._model_cache_dir)
                peak_rss = max(peak_rss, snap.rss_mb)

            snap = capture_resource_snapshot(model_cache_dir=self._model_cache_dir)
            n = len(mode_results)
            if n == 0:
                summaries.append(
                    RetrievalModeSummary(
                        mode=mode,
                        evaluated_cases=0,
                        skipped_cases=skipped_count,
                        recall_at_1=0.0,
                        recall_at_3=0.0,
                        recall_at_5=0.0,
                        precision_at_5=0.0,
                        mrr=0.0,
                        ndcg_at_5=0.0,
                        latency_p50_ms=0.0,
                        latency_p95_ms=0.0,
                        mean_candidate_count=0.0,
                        fallback_rate=0.0,
                        cross_program_leakage_rate=0.0,
                        peak_rss_mb=max(peak_rss, snap.rss_mb),
                        gpu_available=snap.gpu_available,
                        model_cache_disk_mb=snap.model_cache_disk_mb,
                    )
                )
            else:
                latencies = [r.latency_ms for r in mode_results]
                summaries.append(
                    RetrievalModeSummary(
                        mode=mode,
                        evaluated_cases=n,
                        skipped_cases=skipped_count,
                        recall_at_1=round(sum(r.recall_at_1 for r in mode_results) / n, 4),
                        recall_at_3=round(sum(r.recall_at_3 for r in mode_results) / n, 4),
                        recall_at_5=round(sum(r.recall_at_5 for r in mode_results) / n, 4),
                        precision_at_5=round(sum(r.precision_at_5 for r in mode_results) / n, 4),
                        mrr=round(sum(r.mrr for r in mode_results) / n, 4),
                        ndcg_at_5=round(sum(r.ndcg_at_5 for r in mode_results) / n, 4),
                        latency_p50_ms=round(percentile(latencies, 50.0), 2),
                        latency_p95_ms=round(percentile(latencies, 95.0), 2),
                        mean_candidate_count=round(
                            sum(r.candidate_count for r in mode_results) / n, 2
                        ),
                        fallback_rate=round(
                            sum(1 for r in mode_results if r.fallback_triggered) / n, 4
                        ),
                        cross_program_leakage_rate=round(
                            sum(1 for r in mode_results if r.cross_program_leakage) / n, 4
                        ),
                        peak_rss_mb=round(max(peak_rss, snap.rss_mb), 2),
                        gpu_available=snap.gpu_available,
                        model_cache_disk_mb=snap.model_cache_disk_mb,
                    )
                )

        return summaries, all_results
