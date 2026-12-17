"""Normalized document parser provider port and mock implementation."""

from studyreg.providers.document_parser.base import DocumentParserProvider
from studyreg.providers.document_parser.exceptions import (
    DocumentParserConfigurationError,
    DocumentParserError,
    DocumentParserExecutionError,
    InvalidExtractionResultError,
    SourceChecksumMismatchError,
    SourceDocumentMismatchError,
)
from studyreg.providers.document_parser.factory import create_document_parser_provider
from studyreg.providers.document_parser.mock import MockDocumentParserProvider
from studyreg.providers.document_parser.schemas import (
    BoundingBox,
    ContentBlock,
    ContentBlockType,
    DocumentExtractionResult,
    ExtractedFigure,
    ExtractedPage,
    ExtractedTable,
    ExtractionConfiguration,
    ExtractionDocumentStatus,
    ExtractionIssue,
    ExtractionMethod,
    PageExtractionStatus,
    ParserCapabilities,
    TableCell,
)

__all__ = [
    "BoundingBox",
    "ContentBlock",
    "ContentBlockType",
    "DocumentExtractionResult",
    "DocumentParserConfigurationError",
    "DocumentParserError",
    "DocumentParserExecutionError",
    "DocumentParserProvider",
    "ExtractedFigure",
    "ExtractedPage",
    "ExtractedTable",
    "ExtractionConfiguration",
    "ExtractionDocumentStatus",
    "ExtractionIssue",
    "ExtractionMethod",
    "InvalidExtractionResultError",
    "MockDocumentParserProvider",
    "PageExtractionStatus",
    "ParserCapabilities",
    "SourceChecksumMismatchError",
    "SourceDocumentMismatchError",
    "TableCell",
    "create_document_parser_provider",
]
