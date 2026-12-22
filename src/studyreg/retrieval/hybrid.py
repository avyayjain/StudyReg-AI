"""Hybrid BM25 + pgvector + RRF + Cross-Encoder orchestrator with deterministic RRF fallback."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError

from sqlalchemy.orm import Session

from studyreg.models.validators import sanitize_error_message
from studyreg.providers.exceptions import ProviderError, ProviderTimeoutError
from studyreg.retrieval.base import (
    CrossEncoderRerankerProvider,
    LexicalBM25RetrieverProvider,
    VectorRetrieverProvider,
)
from studyreg.retrieval.rerank.base import validate_and_reconstruct_reranked
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import (
    HybridCandidate,
    HybridRetrievalResult,
    RerankedCandidate,
    RetrievalScope,
)
from studyreg.security.pii import scrub_pii

logger = logging.getLogger(__name__)


def _safe_warning_detail(exc: BaseException) -> str:
    raw = f"{type(exc).__name__}: {exc}"
    cleaned = sanitize_error_message(raw, max_length=240) or type(exc).__name__
    return scrub_pii(cleaned) or type(exc).__name__


def _to_rrf_fallback_candidates(
    fused: Sequence[HybridCandidate],
    *,
    limit: int,
) -> tuple[RerankedCandidate, ...]:
    return tuple(
        RerankedCandidate(
            chunk_id=candidate.chunk_id,
            source_document_id=candidate.source_document_id,
            regulation_id=candidate.regulation_id,
            regulation_version_id=candidate.regulation_version_id,
            institution_id=candidate.institution_id,
            study_program_id=candidate.study_program_id,
            section_id=candidate.section_id,
            content=candidate.content,
            language=candidate.language,
            page_start=candidate.page_start,
            page_end=candidate.page_end,
            rrf_score=candidate.rrf_score,
            rerank_score=None,
            rank=rank,
            provider="rrf_fallback",
            model_name=None,
        )
        for rank, candidate in enumerate(fused[:limit], start=1)
    )


class HybridRetriever:
    """Five-stage hybrid retrieval orchestrator (BM25 + Vector + RRF + Reranker + Fallback).

    Timeout semantics:
    ``reranker_timeout_seconds`` bounds how long ``retrieve()`` waits for the reranker thread's
    ``Future.result()``. It does NOT forcibly terminate an already-running inference call inside
    the worker thread; instead, a non-blocking semaphore (``_rerank_gate``) caps in-flight
    reranker work so timed-out calls cannot accumulate unboundedly in the background.
    """

    def __init__(
        self,
        *,
        bm25_retriever: LexicalBM25RetrieverProvider,
        vector_retriever: VectorRetrieverProvider,
        reranker: CrossEncoderRerankerProvider | None = None,
        bm25_top_k: int = 30,
        vector_top_k: int = 30,
        rrf_k: int = 60,
        rerank_candidate_limit: int = 25,
        final_context_top_k: int = 6,
        reranker_timeout_seconds: float = 2.0,
        max_inflight_reranks: int = 1,
    ) -> None:
        for name, value in (
            ("bm25_top_k", bm25_top_k),
            ("vector_top_k", vector_top_k),
            ("rerank_candidate_limit", rerank_candidate_limit),
            ("final_context_top_k", final_context_top_k),
            ("max_inflight_reranks", max_inflight_reranks),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k != 60:
            raise ValueError("rrf_k must equal 60 per ADR 0006.")
        if (
            isinstance(reranker_timeout_seconds, bool)
            or not isinstance(reranker_timeout_seconds, (int, float))
            or not math.isfinite(float(reranker_timeout_seconds))
            or float(reranker_timeout_seconds) <= 0.0
        ):
            raise ValueError("reranker_timeout_seconds must be positive and finite.")

        self._bm25_retriever = bm25_retriever
        self._vector_retriever = vector_retriever
        self._reranker = reranker
        self.bm25_top_k = bm25_top_k
        self.vector_top_k = vector_top_k
        self.rrf_k = rrf_k
        self.rerank_candidate_limit = rerank_candidate_limit
        self.final_context_top_k = final_context_top_k
        self.reranker_timeout_seconds = float(reranker_timeout_seconds)
        self._rerank_gate = threading.Semaphore(max_inflight_reranks)
        self._executor = ThreadPoolExecutor(
            max_workers=max_inflight_reranks,
            thread_name_prefix="studyreg-hybrid-rerank",
        )

    def retrieve(
        self,
        session: Session,
        *,
        query: str,
        query_vector: Sequence[float],
        scope: RetrievalScope,
    ) -> HybridRetrievalResult:
        bm25_candidates = self._bm25_retriever.search(
            session,
            query=query,
            scope=scope,
            top_k=self.bm25_top_k,
        )
        vector_candidates = self._vector_retriever.search(
            session,
            query_vector=query_vector,
            scope=scope,
            top_k=self.vector_top_k,
        )
        fused = reciprocal_rank_fusion(
            (
                ("bm25", bm25_candidates),
                ("vector", vector_candidates),
            ),
            rrf_k=self.rrf_k,
        )
        if not fused:
            return HybridRetrievalResult(
                candidates=(),
                reranked=False,
                fallback_reason=None,
                reranker_provider=self._reranker.provider_id if self._reranker else None,
                reranker_model=self._reranker.model_name if self._reranker else None,
                bm25_candidate_count=len(bm25_candidates),
                vector_candidate_count=len(vector_candidates),
                rrf_candidate_count=0,
            )

        if self._reranker is None:
            logger.warning(
                "Cross-encoder reranker is disabled; falling back to RRF rankings (candidates=%d).",
                len(fused),
            )
            return HybridRetrievalResult(
                candidates=_to_rrf_fallback_candidates(fused, limit=self.final_context_top_k),
                reranked=False,
                fallback_reason="reranker_disabled",
                reranker_provider=None,
                reranker_model=None,
                bm25_candidate_count=len(bm25_candidates),
                vector_candidate_count=len(vector_candidates),
                rrf_candidate_count=len(fused),
            )

        rerank_pool = fused[: self.rerank_candidate_limit]
        provider_id = self._reranker.provider_id
        model_name = self._reranker.model_name

        if not self._rerank_gate.acquire(blocking=False):
            logger.warning(
                "Cross-encoder reranker busy from prior timed-out inference; "
                "falling back to RRF rankings (provider=%s).",
                provider_id,
            )
            return HybridRetrievalResult(
                candidates=_to_rrf_fallback_candidates(fused, limit=self.final_context_top_k),
                reranked=False,
                fallback_reason="reranker_timeout",
                reranker_provider=provider_id,
                reranker_model=model_name,
                bm25_candidate_count=len(bm25_candidates),
                vector_candidate_count=len(vector_candidates),
                rrf_candidate_count=len(fused),
            )

        future = self._executor.submit(
            self._reranker.rerank,
            query,
            rerank_pool,
            top_k=self.final_context_top_k,
            timeout_seconds=self.reranker_timeout_seconds,
        )
        future.add_done_callback(lambda _fut: self._rerank_gate.release())

        try:
            raw_reranked = future.result(timeout=self.reranker_timeout_seconds)
            validated = validate_and_reconstruct_reranked(
                rerank_pool,
                raw_reranked,
                top_k=self.final_context_top_k,
                default_provider=provider_id,
                default_model=model_name,
            )
            return HybridRetrievalResult(
                candidates=validated,
                reranked=True,
                fallback_reason=None,
                reranker_provider=provider_id,
                reranker_model=model_name,
                bm25_candidate_count=len(bm25_candidates),
                vector_candidate_count=len(vector_candidates),
                rrf_candidate_count=len(fused),
            )
        except (FutureTimeoutError, ProviderTimeoutError) as exc:
            logger.warning(
                "Cross-encoder reranker timed out; falling back to RRF rankings "
                "(provider=%s, detail=%s).",
                provider_id,
                _safe_warning_detail(exc),
            )
            fallback_reason = "reranker_timeout"
        except (ProviderError, ImportError, OSError, RuntimeError) as exc:
            logger.warning(
                "Cross-encoder reranker unavailable or failed; falling back to RRF rankings "
                "(provider=%s, detail=%s).",
                provider_id,
                _safe_warning_detail(exc),
            )
            fallback_reason = "reranker_error"
        except (ValueError, TypeError) as exc:
            logger.warning(
                "Cross-encoder reranker returned malformed output; falling back to RRF rankings "
                "(provider=%s, detail=%s).",
                provider_id,
                _safe_warning_detail(exc),
            )
            fallback_reason = "reranker_malformed_output"

        return HybridRetrievalResult(
            candidates=_to_rrf_fallback_candidates(fused, limit=self.final_context_top_k),
            reranked=False,
            fallback_reason=fallback_reason,
            reranker_provider=provider_id,
            reranker_model=model_name,
            bm25_candidate_count=len(bm25_candidates),
            vector_candidate_count=len(vector_candidates),
            rrf_candidate_count=len(fused),
        )
