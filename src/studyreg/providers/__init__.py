"""Swappable model provider abstractions, schemas, exceptions, and factories."""

from __future__ import annotations

from studyreg.providers.embeddings import (
    BaseEmbeddingProvider,
    EmbeddingProvider,
    MockEmbeddingProvider,
)
from studyreg.providers.exceptions import (
    EmbeddingValidationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderExecutionError,
    ProviderTimeoutError,
)
from studyreg.providers.factory import create_embedding_provider, create_llm_client
from studyreg.providers.llm import LLMClient, MockLLMClient
from studyreg.providers.schemas import (
    EmbeddingBatchResult,
    EmbeddingQueryResult,
    LLMGenerationRequest,
    LLMGenerationResponse,
    LLMMessage,
    TokenUsage,
    validate_embedding_batch,
    validate_embedding_vector,
)

__all__ = [
    "BaseEmbeddingProvider",
    "EmbeddingBatchResult",
    "EmbeddingProvider",
    "EmbeddingQueryResult",
    "EmbeddingValidationError",
    "LLMClient",
    "LLMGenerationRequest",
    "LLMGenerationResponse",
    "LLMMessage",
    "MockEmbeddingProvider",
    "MockLLMClient",
    "ProviderConfigurationError",
    "ProviderError",
    "ProviderExecutionError",
    "ProviderTimeoutError",
    "TokenUsage",
    "create_embedding_provider",
    "create_llm_client",
    "validate_embedding_batch",
    "validate_embedding_vector",
]
