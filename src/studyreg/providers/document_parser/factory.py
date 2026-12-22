"""Explicit document parser provider factory."""

from __future__ import annotations

from studyreg.providers.document_parser.base import DocumentParserProvider
from studyreg.providers.document_parser.exceptions import DocumentParserConfigurationError
from studyreg.providers.document_parser.mock import MockDocumentParserProvider
from studyreg.providers.document_parser.pdfplumber_tesseract import PdfPlumberTesseractParser


def create_document_parser_provider(
    provider_name: str,
    *,
    app_environment: str | None = None,
    tesseract_cmd: str | None = None,
) -> DocumentParserProvider:
    """Create a named parser provider without a mock fallback."""

    if not isinstance(provider_name, str) or not provider_name.strip():
        raise DocumentParserConfigurationError(
            "PARSER_PROVIDER is missing or empty.",
            error_code="MISSING_PROVIDER_CONFIGURATION",
        )
    if not isinstance(app_environment, str) or not app_environment.strip():
        raise DocumentParserConfigurationError(
            "APP_ENV is missing or empty.",
            error_code="MISSING_APP_ENVIRONMENT",
        )

    normalized = provider_name.strip().lower()
    environment = app_environment.strip().lower()
    if normalized in {"pdfplumber_tesseract", "pdfplumber"}:
        return PdfPlumberTesseractParser(tesseract_cmd=tesseract_cmd)
    if normalized == "mock":
        if environment == "test":
            return MockDocumentParserProvider()
        if environment in {"production", "development", "staging"}:
            raise DocumentParserConfigurationError(
                f"Mock document parser provider must not be used in {environment}.",
                provider="mock",
                error_code="MOCK_FORBIDDEN_IN_ENVIRONMENT",
            )
        raise DocumentParserConfigurationError(
            f"Mock document parser provider requires explicit test environment; got {environment}.",
            provider="mock",
            error_code="INVALID_APP_ENVIRONMENT",
        )
    raise DocumentParserConfigurationError(
        f"Document parser provider '{normalized}' is not implemented; no silent fallback.",
        provider=normalized,
        error_code="PROVIDER_NOT_IMPLEMENTED",
    )
