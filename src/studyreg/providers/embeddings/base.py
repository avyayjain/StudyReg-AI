"""Provider-independent contract and validation helper for text embeddings."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from studyreg.providers.exceptions import EmbeddingValidationError
from studyreg.providers.schemas import (
    EmbeddingBatchResult,
    EmbeddingQueryResult,
    TokenUsage,
    validate_embedding_batch,
    validate_embedding_vector,
)


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Contract for embedding providers supporting distinct query and document methods."""

    @property
    def provider_id(self) -> str:
        """Stable identifier of the backend provider (e.g., 'mock', 'local', 'eu_api')."""
        ...

    @property
    def model_id(self) -> str:
        """Stable model name and/or revision identifier."""
        ...

    @property
    def dimensions(self) -> int:
        """Fixed output embedding dimensionality."""
        ...

    def embed_query(self, query: str) -> EmbeddingQueryResult:
        """Generate a validated embedding vector for a single search query."""
        ...

    def embed_documents(self, texts: Sequence[str]) -> EmbeddingBatchResult:
        """Generate validated embedding vectors for a batch of document texts."""
        ...


class BaseEmbeddingProvider(ABC):
    """Optional base class enforcing input checks and output vector validation."""

    def __init__(self, *, provider_id: str, model_id: str, dimensions: int) -> None:
        if not provider_id.strip():
            raise ValueError("provider_id must not be empty.")
        if not model_id.strip():
            raise ValueError("model_id must not be empty.")
        if dimensions <= 0:
            raise ValueError("dimensions must be a positive integer.")
        self._provider_id = provider_id.strip()
        self._model_id = model_id.strip()
        self._dimensions = dimensions

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @abstractmethod
    def _embed_query_raw(self, query: str) -> tuple[Sequence[float], TokenUsage | None]:
        """Compute a raw query embedding vector (subclasses apply model-specific prefixes)."""

    @abstractmethod
    def _embed_documents_raw(
        self, texts: Sequence[str]
    ) -> tuple[Sequence[Sequence[float]], TokenUsage | None]:
        """Compute raw document embeddings (subclasses apply model-specific prefixes)."""

    def embed_query(self, query: str) -> EmbeddingQueryResult:
        """Validate query input, compute embedding, and verify vector integrity."""
        if not isinstance(query, str) or not query.strip():
            raise EmbeddingValidationError(
                "Query text must be a non-empty string.",
                provider=self._provider_id,
            )
        raw_vector, usage = self._embed_query_raw(query)
        validated = validate_embedding_vector(
            raw_vector,
            expected_dimensions=self._dimensions,
            provider=self._provider_id,
        )
        return EmbeddingQueryResult(
            vector=validated,
            model_id=self._model_id,
            dimensions=self._dimensions,
            usage=usage,
        )

    def embed_documents(self, texts: Sequence[str]) -> EmbeddingBatchResult:
        """Validate batch inputs, compute embeddings, and verify vector integrity."""
        if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence):
            raise EmbeddingValidationError(
                "texts must be a sequence of strings.",
                provider=self._provider_id,
            )
        text_list = list(texts)
        if not text_list:
            raise EmbeddingValidationError(
                "texts batch must contain at least one document string.",
                provider=self._provider_id,
            )
        for idx, item in enumerate(text_list):
            if not isinstance(item, str) or not item.strip():
                raise EmbeddingValidationError(
                    f"Document text at index {idx} must be a non-empty string.",
                    provider=self._provider_id,
                )

        raw_vectors, usage = self._embed_documents_raw(text_list)
        validated = validate_embedding_batch(
            raw_vectors,
            expected_count=len(text_list),
            expected_dimensions=self._dimensions,
            provider=self._provider_id,
        )
        return EmbeddingBatchResult(
            vectors=validated,
            model_id=self._model_id,
            dimensions=self._dimensions,
            input_kind="document",
            usage=usage,
        )
