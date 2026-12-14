"""Provider-independent exception hierarchy with automatic secret/header scrubbing."""

from __future__ import annotations

import re

from studyreg.models.validators import sanitize_error_message
from studyreg.security.pii import scrub_pii

_BEARER_OR_HEADER_PATTERN = re.compile(
    r"(?i)(?:(?:authorization|x-api-key|api-key)\s*:\s*(?:bearer\s+)?[^\s,;]+|bearer\s+\S+)"
)


def _scrub_provider_message(message: str) -> str:
    try:
        cleaned = sanitize_error_message(message, max_length=500) or "Provider error."
        cleaned = _BEARER_OR_HEADER_PATTERN.sub("<redacted-credential>", cleaned)
        scrubbed = scrub_pii(cleaned)
        return scrubbed or "Provider error."
    except Exception:
        return "Provider error."


class ProviderError(Exception):
    """Base exception for embedding and LLM provider failures."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        error_code: str = "PROVIDER_ERROR",
    ) -> None:
        self.provider = provider
        self.error_code = error_code
        super().__init__(_scrub_provider_message(message))


class ProviderConfigurationError(ProviderError):
    """Raised when a provider is unsupported, unconfigured, or misconfigured."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        error_code: str = "PROVIDER_CONFIGURATION_ERROR",
    ) -> None:
        super().__init__(message, provider=provider, error_code=error_code)


class ProviderTimeoutError(ProviderError):
    """Raised when an embedding or LLM request exceeds its timeout budget."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        error_code: str = "PROVIDER_TIMEOUT",
    ) -> None:
        super().__init__(message, provider=provider, error_code=error_code)


class ProviderExecutionError(ProviderError):
    """Raised when a provider fails during execution or returns malformed output."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        error_code: str = "PROVIDER_EXECUTION_ERROR",
    ) -> None:
        super().__init__(message, provider=provider, error_code=error_code)


class EmbeddingValidationError(ProviderError):
    """Raised when embedding inputs or returned vectors fail integrity validation."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        error_code: str = "EMBEDDING_VALIDATION_ERROR",
    ) -> None:
        super().__init__(message, provider=provider, error_code=error_code)
