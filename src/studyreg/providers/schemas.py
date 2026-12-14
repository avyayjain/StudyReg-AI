"""Typed provider-independent schemas and vector validation helpers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from studyreg.providers.exceptions import EmbeddingValidationError


class TokenUsage(BaseModel):
    """Optional token accounting returned by embedding or LLM providers."""

    model_config = ConfigDict(frozen=True)

    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class EmbeddingQueryResult(BaseModel):
    """Validated embedding vector result for a single search query."""

    model_config = ConfigDict(frozen=True)

    vector: list[float]
    model_id: str = Field(min_length=1)
    dimensions: int = Field(gt=0)
    usage: TokenUsage | None = None


class EmbeddingBatchResult(BaseModel):
    """Validated embedding vectors for a batch of document texts."""

    model_config = ConfigDict(frozen=True)

    vectors: list[list[float]]
    model_id: str = Field(min_length=1)
    dimensions: int = Field(gt=0)
    input_kind: Literal["document", "query"] = "document"
    usage: TokenUsage | None = None


class LLMMessage(BaseModel):
    """Single message turn in an LLM conversation request."""

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("LLMMessage content must not be blank.")
        return value


class LLMGenerationRequest(BaseModel):
    """Provider-independent generation request payload."""

    model_config = ConfigDict(frozen=True)

    system_prompt: str | None = None
    messages: list[LLMMessage] = Field(min_length=1)
    context_chunks: list[str] = Field(default_factory=list)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=512, gt=0, le=8192)
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    stop_sequences: list[str] = Field(default_factory=list)


class LLMGenerationResponse(BaseModel):
    """Provider-independent generation response payload."""

    model_config = ConfigDict(frozen=True)

    text: str
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    finish_reason: Literal["stop", "length", "error", "mock"] = "stop"
    usage: TokenUsage | None = None


def validate_embedding_vector(
    vector: Sequence[float],
    *,
    expected_dimensions: int,
    provider: str | None = None,
) -> list[float]:
    """Validate that a returned embedding vector has exact dimensions and finite floats."""
    if expected_dimensions <= 0:
        raise EmbeddingValidationError(
            "expected_dimensions must be positive.",
            provider=provider,
        )
    if isinstance(vector, (str, bytes)) or not isinstance(vector, Sequence):
        raise EmbeddingValidationError(
            "Embedding vector must be a numeric sequence.",
            provider=provider,
        )
    if len(vector) != expected_dimensions:
        raise EmbeddingValidationError(
            f"Expected embedding dimension {expected_dimensions}, got {len(vector)}.",
            provider=provider,
        )

    validated: list[float] = []
    for item in vector:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise EmbeddingValidationError(
                "Embedding vector elements must be numeric.",
                provider=provider,
            )
        as_float = float(item)
        if not math.isfinite(as_float):
            raise EmbeddingValidationError(
                "Embedding vector contains NaN or infinite values.",
                provider=provider,
            )
        validated.append(as_float)
    return validated


def validate_embedding_batch(
    vectors: Sequence[Sequence[float]],
    *,
    expected_count: int,
    expected_dimensions: int,
    provider: str | None = None,
) -> list[list[float]]:
    """Validate batch size, per-vector dimensions, and numeric finiteness."""
    if len(vectors) != expected_count:
        raise EmbeddingValidationError(
            f"Expected {expected_count} embedding vectors, got {len(vectors)}.",
            provider=provider,
        )
    return [
        validate_embedding_vector(
            vec,
            expected_dimensions=expected_dimensions,
            provider=provider,
        )
        for vec in vectors
    ]
