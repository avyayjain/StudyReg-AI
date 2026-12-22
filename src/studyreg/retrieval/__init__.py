"""Hybrid semantic and lexical retrieval package."""

from studyreg.retrieval.base import LexicalBM25RetrieverProvider, VectorRetrieverProvider
from studyreg.retrieval.factory import (
    create_pgvector_retriever,
    create_scoped_bm25_retriever,
)
from studyreg.retrieval.lexical.scoped_python import ScopedPythonBM25Retriever
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import (
    HybridCandidate,
    RetrievalCandidate,
    RetrievalScope,
)
from studyreg.retrieval.scope import build_retrieval_scope
from studyreg.retrieval.vector.pgvector import PgvectorRetriever

__all__ = [
    "HybridCandidate",
    "LexicalBM25RetrieverProvider",
    "PgvectorRetriever",
    "RetrievalCandidate",
    "RetrievalScope",
    "ScopedPythonBM25Retriever",
    "VectorRetrieverProvider",
    "build_retrieval_scope",
    "create_pgvector_retriever",
    "create_scoped_bm25_retriever",
    "reciprocal_rank_fusion",
]
