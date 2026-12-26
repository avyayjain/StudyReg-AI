"""Swappable model provider abstractions, schemas, exceptions, and factories."""

from __future__ import annotations

from studyreg.providers.boundary import (
    INTERNAL_ONLY_PROVIDERS,
    OutboundLLMRequest,
    prepare_outbound_llm_request,
)
from studyreg.providers.document_parser import (
    BoundingBox,
    ContentBlock,
    DiagnosticCode,
    DocumentExtractionResult,
    DocumentParserProvider,
    ExtractedDocument,
    ExtractedElement,
    ExtractedPage,
    ExtractedTable,
    ExtractedTableCell,
    ExtractionConfiguration,
    ExtractionDiagnostic,
    ExtractionMetadata,
    ExtractionOutcome,
    MockDocumentParserProvider,
)
from studyreg.providers.embeddings import (
    BaseEmbeddingProvider,
    EmbeddingProvider,
    LocalEmbeddingProvider,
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
from studyreg.providers.llm import LlamaCppLLMClient, LLMClient, MockLLMClient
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
    "BoundingBox",
    "ContentBlock",
    "EmbeddingBatchResult",
    "EmbeddingProvider",
    "EmbeddingQueryResult",
    "EmbeddingValidationError",
    "DocumentExtractionResult",
    "DiagnosticCode",
    "ExtractedDocument",
    "ExtractedElement",
    "ExtractedTableCell",
    "ExtractionDiagnostic",
    "ExtractionMetadata",
    "ExtractionOutcome",
    "DocumentParserProvider",
    "INTERNAL_ONLY_PROVIDERS",
    "LLMClient",
    "LocalEmbeddingProvider",
    "LLMGenerationRequest",
    "LLMGenerationResponse",
    "LLMMessage",
    "LlamaCppLLMClient",
    "MockEmbeddingProvider",
    "MockLLMClient",
    "MockDocumentParserProvider",
    "OutboundLLMRequest",
    "ExtractedPage",
    "ExtractedTable",
    "ExtractionConfiguration",
    "ProviderConfigurationError",
    "ProviderError",
    "ProviderExecutionError",
    "ProviderTimeoutError",
    "TokenUsage",
    "create_embedding_provider",
    "create_llm_client",
    "prepare_outbound_llm_request",
    "validate_embedding_batch",
    "validate_embedding_vector",
]
