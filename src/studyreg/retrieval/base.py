"""Retrieval provider protocols."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from studyreg.retrieval.schemas import (
    HybridCandidate,
    HybridRetrievalResult,
    RerankedCandidate,
    RetrievalCandidate,
    RetrievalScope,
)


@runtime_checkable
class LexicalBM25RetrieverProvider(Protocol):
    @property
    def provider_id(self) -> str: ...

    def search(
        self,
        session: Session,
        *,
        query: str,
        scope: RetrievalScope,
        top_k: int,
    ) -> tuple[RetrievalCandidate, ...]: ...


@runtime_checkable
class VectorRetrieverProvider(Protocol):
    @property
    def provider_id(self) -> str: ...

    def search(
        self,
        session: Session,
        *,
        query_vector: Sequence[float],
        scope: RetrievalScope,
        top_k: int,
    ) -> tuple[RetrievalCandidate, ...]: ...


@runtime_checkable
class CrossEncoderRerankerProvider(Protocol):
    @property
    def provider_id(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def rerank(
        self,
        query: str,
        candidates: Sequence[HybridCandidate],
        *,
        top_k: int,
        timeout_seconds: float | None = None,
    ) -> tuple[RerankedCandidate, ...]: ...


@runtime_checkable
class RetrieverProvider(Protocol):
    def retrieve(
        self,
        session: Session,
        *,
        query: str,
        query_vector: Sequence[float],
        scope: RetrievalScope,
    ) -> HybridRetrievalResult: ...
