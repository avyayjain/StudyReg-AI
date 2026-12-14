"""Dependency-injected factories for embedding providers and LLM clients.

Factories construct provider instances on demand from explicit or centralized
`Settings` without creating import-time clients, global singletons, or silent
fallbacks from real providers to mocks.
"""

from __future__ import annotations

from studyreg.config import Settings, get_settings
from studyreg.providers.embeddings import EmbeddingProvider, MockEmbeddingProvider
from studyreg.providers.exceptions import ProviderConfigurationError
from studyreg.providers.llm import LLMClient, MockLLMClient


def create_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    """Instantiate the configured EmbeddingProvider or fail explicitly."""
    cfg = settings if settings is not None else get_settings()
    provider = cfg.EMBEDDING_PROVIDER

    if provider == "mock":
        return MockEmbeddingProvider(
            model_id=cfg.EMBEDDING_MODEL,
            dimensions=cfg.EMBEDDING_DIMENSIONS,
        )

    if provider in {"local", "eu_api"}:
        raise ProviderConfigurationError(
            f"Embedding provider '{provider}' is not implemented in Phase 0; "
            "no silent fallback to mock is permitted.",
            provider=provider,
            error_code="PROVIDER_NOT_IMPLEMENTED",
        )

    raise ProviderConfigurationError(
        f"Unsupported embedding provider: '{provider}'.",
        provider=provider,
        error_code="UNSUPPORTED_PROVIDER",
    )


def create_llm_client(settings: Settings | None = None) -> LLMClient:
    """Instantiate the configured LLMClient or fail explicitly."""
    cfg = settings if settings is not None else get_settings()
    provider = cfg.LLM_PROVIDER

    if provider == "mock":
        return MockLLMClient(model_id=cfg.LLM_MODEL)

    if provider in {"local", "eu_api"}:
        raise ProviderConfigurationError(
            f"LLM provider '{provider}' is not implemented in Phase 0; "
            "no silent fallback to mock is permitted.",
            provider=provider,
            error_code="PROVIDER_NOT_IMPLEMENTED",
        )

    raise ProviderConfigurationError(
        f"Unsupported LLM provider: '{provider}'.",
        provider=provider,
        error_code="UNSUPPORTED_PROVIDER",
    )
