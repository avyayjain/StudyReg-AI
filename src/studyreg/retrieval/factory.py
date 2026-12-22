"""Explicit construction helpers for retrieval providers."""

from __future__ import annotations

from studyreg.retrieval.lexical.scoped_python import ScopedPythonBM25Retriever
from studyreg.retrieval.vector.pgvector import PgvectorRetriever


def create_scoped_bm25_retriever(*, max_cached_indexes: int = 64) -> ScopedPythonBM25Retriever:
    return ScopedPythonBM25Retriever(max_cached_indexes=max_cached_indexes)


def create_pgvector_retriever(
    *,
    model_name: str = "intfloat/multilingual-e5-small",
) -> PgvectorRetriever:
    return PgvectorRetriever(model_name=model_name)
