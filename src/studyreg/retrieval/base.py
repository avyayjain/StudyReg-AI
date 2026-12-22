"""Retrieval provider protocols."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from studyreg.retrieval.schemas import RetrievalCandidate, RetrievalScope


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
