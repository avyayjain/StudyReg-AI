"""Typed parser failures and normalized-output validation errors."""

from __future__ import annotations

from studyreg.providers.exceptions import ProviderError


class DocumentParserError(ProviderError):
    pass


class DocumentParserConfigurationError(DocumentParserError):
    pass


class DocumentParserExecutionError(DocumentParserError):
    pass


class InvalidExtractionResultError(DocumentParserError):
    pass


class SourceDocumentMismatchError(InvalidExtractionResultError):
    pass


class SourceChecksumMismatchError(SourceDocumentMismatchError):
    pass
