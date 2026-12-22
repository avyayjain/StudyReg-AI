"""Hybrid semantic and lexical retrieval package."""

from studyreg.retrieval.base import (
    CrossEncoderRerankerProvider,
    LexicalBM25RetrieverProvider,
    RetrieverProvider,
    VectorRetrieverProvider,
)
from studyreg.retrieval.factory import (
    create_hybrid_retriever,
    create_pgvector_retriever,
    create_reranker,
    create_scoped_bm25_retriever,
)
from studyreg.retrieval.hybrid import HybridRetriever
from studyreg.retrieval.lexical.scoped_python import ScopedPythonBM25Retriever
from studyreg.retrieval.rerank import (
    LocalCrossEncoderReranker,
    MockCrossEncoderReranker,
    validate_and_reconstruct_reranked,
)
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import (
    HybridCandidate,
    HybridRetrievalResult,
    RerankedCandidate,
    RetrievalCandidate,
    RetrievalScope,
)
from studyreg.retrieval.scope import build_retrieval_scope
from studyreg.retrieval.vector.pgvector import PgvectorRetriever

__all__ = [
    "CrossEncoderRerankerProvider",
    "HybridCandidate",
    "HybridRetrievalResult",
    "HybridRetriever",
    "LexicalBM25RetrieverProvider",
    "LocalCrossEncoderReranker",
    "MockCrossEncoderReranker",
    "PgvectorRetriever",
    "RerankedCandidate",
    "RetrievalCandidate",
    "RetrievalScope",
    "RetrieverProvider",
    "ScopedPythonBM25Retriever",
    "VectorRetrieverProvider",
    "build_retrieval_scope",
    "create_hybrid_retriever",
    "create_pgvector_retriever",
    "create_reranker",
    "create_scoped_bm25_retriever",
    "reciprocal_rank_fusion",
    "validate_and_reconstruct_reranked",
]
