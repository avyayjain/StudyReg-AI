"""Typed parser failures and normalized-output validation errors."""

from __future__ import annotations

from studyreg.providers.exceptions import ProviderError


class DocumentParserError(ProviderError):
    pass


class DocumentParserConfigurationError(DocumentParserError):
    pass


class DocumentParserExecutionError(DocumentParserError):
    pass


class UnsupportedFileError(DocumentParserExecutionError):
    pass


class UnsupportedPDFError(UnsupportedFileError):
    pass


class CorruptedPDFError(DocumentParserExecutionError):
    pass


class PasswordProtectedPDFError(DocumentParserExecutionError):
    pass


class EmptyDocumentError(DocumentParserExecutionError):
    pass


class ParserUnavailableError(DocumentParserExecutionError):
    pass


class ParserTimeoutError(DocumentParserExecutionError):
    pass


class PartialExtractionError(DocumentParserExecutionError):
    pass


class ExtractionFailureError(DocumentParserExecutionError):
    pass


class InvalidExtractionResultError(DocumentParserError):
    pass


class SourceDocumentMismatchError(InvalidExtractionResultError):
    pass


class SourceChecksumMismatchError(SourceDocumentMismatchError):
    pass
