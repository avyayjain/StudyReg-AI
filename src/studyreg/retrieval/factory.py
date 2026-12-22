"""Explicit construction helpers for retrieval and reranking providers."""

from __future__ import annotations

from studyreg.config import Settings, get_settings
from studyreg.providers.exceptions import ProviderConfigurationError
from studyreg.retrieval.base import CrossEncoderRerankerProvider
from studyreg.retrieval.hybrid import HybridRetriever
from studyreg.retrieval.lexical.scoped_python import ScopedPythonBM25Retriever
from studyreg.retrieval.rerank.local import LocalCrossEncoderReranker
from studyreg.retrieval.rerank.mock import MockCrossEncoderReranker
from studyreg.retrieval.vector.pgvector import PgvectorRetriever


def create_scoped_bm25_retriever(*, max_cached_indexes: int = 64) -> ScopedPythonBM25Retriever:
    return ScopedPythonBM25Retriever(max_cached_indexes=max_cached_indexes)


def create_pgvector_retriever(
    *,
    model_name: str = "intfloat/multilingual-e5-small",
) -> PgvectorRetriever:
    return PgvectorRetriever(model_name=model_name)


def create_reranker(
    settings: Settings | None = None,
) -> CrossEncoderRerankerProvider | None:
    """Instantiate the configured CrossEncoderRerankerProvider or None when disabled."""
    cfg = settings if settings is not None else get_settings()
    provider = (cfg.RERANKER_PROVIDER or "").strip().lower()
    if provider == "disabled":
        return None
    if provider == "mock":
        if cfg.APP_ENV == "production":
            raise ProviderConfigurationError(
                "Mock reranker provider must not be used in production.",
                provider=provider,
                error_code="MOCK_FORBIDDEN_IN_PRODUCTION",
            )
        return MockCrossEncoderReranker(model_name=cfg.RERANKER_MODEL)
    if provider == "local":
        return LocalCrossEncoderReranker(
            model_name=cfg.RERANKER_MODEL,
            device=cfg.RERANKER_DEVICE,
            batch_size=cfg.RERANKER_BATCH_SIZE,
        )
    raise ProviderConfigurationError(
        f"Unsupported RERANKER_PROVIDER '{provider}'.",
        provider=provider,
        error_code="UNSUPPORTED_RERANKER_PROVIDER",
    )


def create_hybrid_retriever(
    settings: Settings | None = None,
    *,
    bm25_retriever: ScopedPythonBM25Retriever | None = None,
    vector_retriever: PgvectorRetriever | None = None,
    reranker: CrossEncoderRerankerProvider | None = None,
    use_configured_reranker: bool = True,
) -> HybridRetriever:
    """Build a HybridRetriever wired from Settings and existing retrieval components."""
    cfg = settings if settings is not None else get_settings()
    resolved_reranker = (
        reranker
        if reranker is not None
        else (create_reranker(cfg) if use_configured_reranker else None)
    )
    return HybridRetriever(
        bm25_retriever=bm25_retriever or create_scoped_bm25_retriever(),
        vector_retriever=vector_retriever
        or create_pgvector_retriever(model_name=cfg.EMBEDDING_MODEL),
        reranker=resolved_reranker,
        bm25_top_k=cfg.BM25_TOP_K,
        vector_top_k=cfg.VECTOR_TOP_K,
        rrf_k=cfg.RRF_K,
        rerank_candidate_limit=cfg.RERANK_CANDIDATE_LIMIT,
        final_context_top_k=cfg.FINAL_CONTEXT_TOP_K,
        reranker_timeout_seconds=cfg.RERANKER_TIMEOUT_SECONDS,
    )
