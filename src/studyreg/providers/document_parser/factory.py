"""Explicit document parser provider factory."""

from __future__ import annotations

from studyreg.providers.document_parser.base import DocumentParserProvider
from studyreg.providers.document_parser.exceptions import DocumentParserConfigurationError
from studyreg.providers.document_parser.mock import MockDocumentParserProvider


def create_document_parser_provider(
    provider_name: str,
    *,
    app_environment: str = "test",
) -> DocumentParserProvider:
    """Create a named parser provider without a mock fallback."""

    normalized = provider_name.strip().lower()
    if normalized == "mock":
        if app_environment.strip().lower() == "production":
            raise DocumentParserConfigurationError(
                "Mock document parser provider must not be used in production.",
                provider="mock",
                error_code="MOCK_FORBIDDEN_IN_PRODUCTION",
            )
        return MockDocumentParserProvider()
    if not normalized:
        raise DocumentParserConfigurationError(
            "PARSER_PROVIDER is missing or empty.",
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )
    raise DocumentParserConfigurationError(
        f"Document parser provider '{normalized}' is not implemented; no silent fallback.",
        provider=normalized,
        error_code="PROVIDER_NOT_IMPLEMENTED",
    )
