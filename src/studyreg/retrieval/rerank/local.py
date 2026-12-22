"""Lazy, CPU-first local multilingual CrossEncoder reranker (no downloads)."""

from __future__ import annotations

import importlib
import math
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError

from studyreg.providers.exceptions import ProviderExecutionError, ProviderTimeoutError
from studyreg.retrieval.rerank.base import validate_and_reconstruct_reranked
from studyreg.retrieval.schemas import HybridCandidate, RerankedCandidate


class LocalCrossEncoderReranker:
    """Lazy local CrossEncoder adapter with strictly local loading and bounded worker execution.

    Timeout semantics:
    ``timeout_seconds`` bounds how long the calling thread waits for ``Future.result()``.
    It does NOT forcibly terminate an already-running C++/PyTorch inference call on the worker
    thread. To prevent unbounded background inference work from piling up after timeouts, a
    non-blocking concurrency semaphore (``_inflight_gate``) rejects new inference calls
    immediately with ``ProviderTimeoutError`` while a prior timed-out call is still running.
    """

    provider_id = "local_cross_encoder"

    def __init__(
        self,
        *,
        model_name: str = "BAAI/bge-reranker-v2-m3",
        device: str = "cpu",
        batch_size: int = 8,
        model_cache_dir: str | None = None,
        max_inflight: int = 1,
    ) -> None:
        if not model_name.strip():
            raise ValueError("model_name must not be empty.")
        if device not in {"cpu", "cuda", "auto"}:
            raise ValueError("device must be cpu, cuda, or auto.")
        if isinstance(batch_size, bool) or batch_size < 1 or batch_size > 32:
            raise ValueError("batch_size must be between 1 and 32.")
        if isinstance(max_inflight, bool) or max_inflight < 1:
            raise ValueError("max_inflight must be at least 1.")

        self._model_name = model_name.strip()
        self._device = "cpu" if device in {"cpu", "auto"} else device
        self._batch_size = batch_size
        self._model_cache_dir = model_cache_dir
        self._model: object | None = None
        self._model_lock = threading.Lock()
        self._inflight_gate = threading.Semaphore(max_inflight)
        self._executor = ThreadPoolExecutor(
            max_workers=max_inflight,
            thread_name_prefix="studyreg-reranker",
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    def _load_model(self) -> object:
        with self._model_lock:
            if self._model is not None:
                return self._model
            try:
                module = importlib.import_module("sentence_transformers")
            except ImportError as exc:
                raise ProviderExecutionError(
                    "Local cross-encoder runtime is unavailable.",
                    provider=self.provider_id,
                    error_code="LOCAL_RERANKER_RUNTIME_UNAVAILABLE",
                ) from exc

            cross_encoder_cls = getattr(module, "CrossEncoder", None)
            if cross_encoder_cls is None:
                raise ProviderExecutionError(
                    "CrossEncoder runtime class is unavailable.",
                    provider=self.provider_id,
                    error_code="LOCAL_RERANKER_RUNTIME_UNAVAILABLE",
                )

            try:
                kwargs: dict[str, object] = {
                    "device": self._device,
                    "local_files_only": True,
                }
                if self._model_cache_dir:
                    kwargs["cache_folder"] = self._model_cache_dir
                self._model = cross_encoder_cls(self._model_name, **kwargs)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ProviderExecutionError(
                    "Local cross-encoder model files are unavailable or incompatible.",
                    provider=self.provider_id,
                    error_code="LOCAL_RERANKER_MODEL_UNAVAILABLE",
                ) from exc
            return self._model

    def _predict_scores(self, pairs: list[tuple[str, str]]) -> list[float]:
        model = self._load_model()
        raw_scores = model.predict(  # type: ignore[attr-defined]
            pairs,
            batch_size=self._batch_size,
            show_progress_bar=False,
        )
        scores = [float(score) for score in raw_scores]
        if len(scores) != len(pairs) or any(not math.isfinite(score) for score in scores):
            raise ProviderExecutionError(
                "Local cross-encoder returned invalid or non-finite scores.",
                provider=self.provider_id,
                error_code="LOCAL_RERANKER_INVALID_OUTPUT",
            )
        return scores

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

        if not self._inflight_gate.acquire(blocking=False):
            raise ProviderTimeoutError(
                "Local cross-encoder worker is busy from a prior timed-out inference.",
                provider=self.provider_id,
                error_code="LOCAL_RERANKER_WORKER_BUSY",
            )

        pairs = [(query, candidate.content) for candidate in candidates]
        future = self._executor.submit(self._predict_scores, pairs)
        future.add_done_callback(lambda _fut: self._inflight_gate.release())

        try:
            scores = future.result(timeout=float(timeout_seconds) if timeout_seconds else None)
        except FutureTimeoutError as exc:
            raise ProviderTimeoutError(
                "Local cross-encoder wait timeout exceeded.",
                provider=self.provider_id,
                error_code="LOCAL_RERANKER_TIMEOUT",
            ) from exc

        raw = [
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
            for idx, (candidate, score) in enumerate(zip(candidates, scores, strict=True), start=1)
        ]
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
