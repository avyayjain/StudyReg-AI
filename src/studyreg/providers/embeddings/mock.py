"""Deterministic offline mock embedding provider for unit and pipeline testing."""

from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Sequence

from studyreg.providers.embeddings.base import BaseEmbeddingProvider
from studyreg.providers.schemas import TokenUsage


class MockEmbeddingProvider(BaseEmbeddingProvider):
    """Deterministic test-only embedding provider with zero network or model weights."""

    def __init__(
        self,
        *,
        model_id: str = "mock-embedding-v1",
        dimensions: int = 384,
    ) -> None:
        super().__init__(provider_id="mock", model_id=model_id, dimensions=dimensions)

    def _deterministic_unit_vector(self, *, kind: str, text: str) -> list[float]:
        values: list[float] = []
        counter = 0
        while len(values) < self._dimensions:
            digest = hashlib.sha256(f"{kind}:{self._model_id}:{counter}:{text}".encode()).digest()
            # Unpack 8 signed 32-bit ints per SHA-256 digest block and map to [-1.0, 1.0].
            for chunk_int in struct.unpack(">8i", digest):
                values.append(chunk_int / 2147483648.0)
                if len(values) == self._dimensions:
                    break
            counter += 1

        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0.0:
            values[0] = 1.0
            return values
        return [v / norm for v in values]

    def _embed_query_raw(self, query: str) -> tuple[Sequence[float], TokenUsage | None]:
        vector = self._deterministic_unit_vector(kind="query", text=query)
        tokens = max(1, len(query.split()))
        return vector, TokenUsage(prompt_tokens=tokens, total_tokens=tokens)

    def _embed_documents_raw(
        self, texts: Sequence[str]
    ) -> tuple[Sequence[Sequence[float]], TokenUsage | None]:
        vectors = [self._deterministic_unit_vector(kind="document", text=t) for t in texts]
        tokens = sum(max(1, len(t.split())) for t in texts)
        return vectors, TokenUsage(prompt_tokens=tokens, total_tokens=tokens)
