"""Deterministic offline mock cross-encoder reranker for tests."""

from __future__ import annotations

import math
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence

from studyreg.providers.exceptions import ProviderExecutionError
from studyreg.retrieval.rerank.base import validate_and_reconstruct_reranked
from studyreg.retrieval.schemas import HybridCandidate, RerankedCandidate

_WORD_RE = re.compile(r"(?u)[A-Za-zÀ-ÖØ-öø-ÿ0-9§]+")


def _default_bilingual_score(query: str, content: str) -> float:
    q_tokens = {tok.lower() for tok in _WORD_RE.findall(query)}
    c_tokens = {tok.lower() for tok in _WORD_RE.findall(content)}
    if not q_tokens or not c_tokens:
        return 0.0
    overlap = len(q_tokens & c_tokens)
    return float(overlap) / float(len(q_tokens))


class MockCrossEncoderReranker:
    """Deterministic in-memory reranker without model downloads or ML dependencies."""

    provider_id = "mock_cross_encoder"

    def __init__(
        self,
        *,
        model_name: str = "mock-multilingual-cross-encoder",
        scores_by_chunk_id: Mapping[uuid.UUID, float] | None = None,
        score_fn: Callable[[str, HybridCandidate], float] | None = None,
        fail_with: Exception | None = None,
        sleep_seconds: float = 0.0,
        malformed_mode: str | None = None,
    ) -> None:
        if not model_name.strip():
            raise ValueError("model_name must not be empty.")
        self._model_name = model_name.strip()
        self._scores_by_chunk_id = dict(scores_by_chunk_id) if scores_by_chunk_id else None
        self._score_fn = score_fn
        self._fail_with = fail_with
        self._sleep_seconds = sleep_seconds
        self._malformed_mode = malformed_mode

    @property
    def model_name(self) -> str:
        return self._model_name

    def rerank(
        self,
        query: str,
        candidates: Sequence[HybridCandidate],
        *,
        top_k: int,
        timeout_seconds: float | None = None,
    ) -> tuple[RerankedCandidate, ...]:
        if isinstance(top_k, bool) or top_k < 1:
            raise ValueError("top_k must be a positive integer.")
        if not query.strip():
            raise ValueError("query must not be empty.")
        if not candidates:
            return ()
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not math.isfinite(float(timeout_seconds))
            or float(timeout_seconds) <= 0.0
        ):
            raise ValueError("timeout_seconds must be positive and finite.")

        if self._sleep_seconds > 0.0:
            time.sleep(self._sleep_seconds)
        if self._fail_with is not None:
            raise self._fail_with

        if self._malformed_mode == "non_sequence":
            return "malformed"  # type: ignore[return-value]
        if self._malformed_mode == "unknown_id" and candidates:
            first = candidates[0]
            return (
                RerankedCandidate(
                    chunk_id=uuid.uuid4(),
                    source_document_id=first.source_document_id,
                    regulation_id=first.regulation_id,
                    regulation_version_id=first.regulation_version_id,
                    institution_id=first.institution_id,
                    study_program_id=first.study_program_id,
                    section_id=first.section_id,
                    content=first.content,
                    language=first.language,
                    page_start=first.page_start,
                    page_end=first.page_end,
                    rrf_score=first.rrf_score,
                    rerank_score=1.0,
                    rank=1,
                    provider=self.provider_id,
                    model_name=self._model_name,
                ),
            )
        if self._malformed_mode == "duplicate" and candidates:
            first = candidates[0]
            dup = RerankedCandidate(
                chunk_id=first.chunk_id,
                source_document_id=first.source_document_id,
                regulation_id=first.regulation_id,
                regulation_version_id=first.regulation_version_id,
                institution_id=first.institution_id,
                study_program_id=first.study_program_id,
                section_id=first.section_id,
                content=first.content,
                language=first.language,
                page_start=first.page_start,
                page_end=first.page_end,
                rrf_score=first.rrf_score,
                rerank_score=1.0,
                rank=1,
                provider=self.provider_id,
                model_name=self._model_name,
            )
            return (dup, dup)
        if self._malformed_mode == "nan_score" and candidates:
            raise ProviderExecutionError(
                "Mock reranker produced invalid non-finite score.",
                provider=self.provider_id,
                error_code="RERANKER_INVALID_SCORE",
            )

        raw: list[RerankedCandidate] = []
        for idx, candidate in enumerate(candidates, start=1):
            if self._scores_by_chunk_id is not None:
                score = float(self._scores_by_chunk_id.get(candidate.chunk_id, 0.0))
            elif self._score_fn is not None:
                score = float(self._score_fn(query, candidate))
            else:
                score = _default_bilingual_score(query, candidate.content) + candidate.rrf_score

            raw.append(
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
                    rerank_score=score,
                    rank=idx,
                    provider=self.provider_id,
                    model_name=self._model_name,
                )
            )
        raw.sort(
            key=lambda item: (-(item.rerank_score or 0.0), str(item.chunk_id)),
        )
        return validate_and_reconstruct_reranked(
            candidates,
            raw[:top_k],
            top_k=top_k,
            default_provider=self.provider_id,
            default_model=self._model_name,
        )
