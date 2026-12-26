"""Dependency-injected factories for embedding providers and LLM clients.

Factories construct provider instances on demand from explicit or centralized
`Settings` without creating import-time clients, global singletons, or silent
fallbacks from real providers to mocks.
"""

from __future__ import annotations

import math

from studyreg.config import Settings, get_settings
from studyreg.config.settings import (
    MAX_EMBEDDING_DIMENSIONS,
    MAX_PROVIDER_TIMEOUT_SECONDS,
    SCHEMA_EMBEDDING_DIMENSIONS,
)
from studyreg.providers.embeddings import (
    EmbeddingProvider,
    LocalEmbeddingProvider,
    MockEmbeddingProvider,
)
from studyreg.providers.exceptions import ProviderConfigurationError
from studyreg.providers.llm import LlamaCppLLMClient, LLMClient, MockLLMClient

SUPPORTED_PROVIDERS = frozenset({"mock", "local", "eu_api"})


def _resolve_settings(settings: Settings | None) -> Settings:
    if settings is None:
        return get_settings()
    if not isinstance(settings, Settings):
        raise ProviderConfigurationError(
            "settings must be an instance of Settings.",
            error_code="INVALID_SETTINGS",
        )
    return settings


def _validate_timeout(value: object, *, provider: str, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderConfigurationError(
            f"{label} must be a positive finite number.",
            provider=provider,
            error_code="INVALID_TIMEOUT",
        )
    as_float = float(value)
    if not math.isfinite(as_float) or as_float <= 0.0 or as_float > MAX_PROVIDER_TIMEOUT_SECONDS:
        raise ProviderConfigurationError(
            f"{label} must be in (0, {MAX_PROVIDER_TIMEOUT_SECONDS}] seconds.",
            provider=provider,
            error_code="INVALID_TIMEOUT",
        )
    return as_float


def create_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    """Instantiate the configured EmbeddingProvider or fail explicitly."""
    cfg = _resolve_settings(settings)
    provider = (cfg.EMBEDDING_PROVIDER or "").strip().lower()
    if not provider:
        raise ProviderConfigurationError(
            "EMBEDDING_PROVIDER is missing or empty.",
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )

    model_id = (cfg.EMBEDDING_MODEL or "").strip()
    if not model_id:
        raise ProviderConfigurationError(
            "EMBEDDING_MODEL is missing or empty.",
            provider=provider,
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )

    dimensions = cfg.EMBEDDING_DIMENSIONS
    if (
        isinstance(dimensions, bool)
        or not isinstance(dimensions, int)
        or dimensions <= 0
        or dimensions > MAX_EMBEDDING_DIMENSIONS
    ):
        raise ProviderConfigurationError(
            f"EMBEDDING_DIMENSIONS must be between 1 and {MAX_EMBEDDING_DIMENSIONS}.",
            provider=provider,
            error_code="INVALID_EMBEDDING_DIMENSIONS",
        )

    if provider != "mock" and dimensions != SCHEMA_EMBEDDING_DIMENSIONS:
        raise ProviderConfigurationError(
            f"Embedding dimension mismatch for '{provider}': database schema expects "
            f"{SCHEMA_EMBEDDING_DIMENSIONS}, got {dimensions}.",
            provider=provider,
            error_code="EMBEDDING_DIMENSION_MISMATCH",
        )

    _validate_timeout(
        cfg.EMBEDDING_TIMEOUT_SECONDS,
        provider=provider,
        label="EMBEDDING_TIMEOUT_SECONDS",
    )

    if provider == "mock":
        if cfg.APP_ENV == "production":
            raise ProviderConfigurationError(
                "Mock embedding provider must not be used in production.",
                provider=provider,
                error_code="MOCK_FORBIDDEN_IN_PRODUCTION",
            )
        return MockEmbeddingProvider(
            model_id=model_id,
            dimensions=dimensions,
        )

    if provider == "local":
        return LocalEmbeddingProvider(
            model_id=model_id,
            model_revision=cfg.EMBEDDING_MODEL_REVISION,
            dimensions=dimensions,
            device=cfg.EMBEDDING_DEVICE,
            batch_size=cfg.EMBEDDING_BATCH_SIZE,
        )

    if provider == "eu_api":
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
    cfg = _resolve_settings(settings)
    provider = (cfg.LLM_PROVIDER or "").strip().lower()
    if not provider:
        raise ProviderConfigurationError(
            "LLM_PROVIDER is missing or empty.",
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )

    model_id = (cfg.LLM_MODEL or "").strip()
    if not model_id:
        raise ProviderConfigurationError(
            "LLM_MODEL is missing or empty.",
            provider=provider,
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )

    _validate_timeout(
        cfg.LLM_TIMEOUT_SECONDS,
        provider=provider,
        label="LLM_TIMEOUT_SECONDS",
    )

    if provider == "mock":
        if cfg.APP_ENV == "production":
            raise ProviderConfigurationError(
                "Mock LLM provider must not be used in production.",
                provider=provider,
                error_code="MOCK_FORBIDDEN_IN_PRODUCTION",
            )
        return MockLLMClient(model_id=model_id)

    if provider == "local":
        return LlamaCppLLMClient(
            model_path=model_id,
            n_threads=cfg.CPU_THREAD_LIMIT,
        )

    if provider == "eu_api":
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
