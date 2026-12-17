"""Engine-independent normalized schemas for document extraction."""

from __future__ import annotations

import math
import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from studyreg.models.validators import sanitize_error_message

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ExtractionDocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    DEGRADED = "degraded"
    FAILED = "failed"


class PageExtractionStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class ExtractionOutcome(StrEnum):
    SUCCESS = "success"
    SUCCESS_WITH_WARNINGS = "success_with_warnings"
    PARTIAL = "partial"
    FAILED = "failed"


class DiagnosticCode(StrEnum):
    UNSUPPORTED_FILE = "unsupported_file"
    CORRUPTED_PDF = "corrupted_pdf"
    PASSWORD_PROTECTED_PDF = "password_protected_pdf"
    EMPTY_DOCUMENT = "empty_document"
    PARTIAL_EXTRACTION = "partial_extraction"
    PARSER_UNAVAILABLE = "parser_unavailable"
    PARSER_TIMEOUT = "parser_timeout"
    EXTRACTION_FAILURE = "extraction_failure"


class ContentBlockType(StrEnum):
    TITLE = "title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    CAPTION = "caption"
    FOOTNOTE = "footnote"
    TABLE_REFERENCE = "table_reference"
    FIGURE_REFERENCE = "figure_reference"
    HEADER = "header"
    FOOTER = "footer"
    UNKNOWN = "unknown"


class ExtractionMethod(StrEnum):
    NATIVE_TEXT = "native_text"
    OCR = "ocr"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class CoordinateSystem(StrEnum):
    """Page-space coordinates; all bounding boxes use PDF points with origin at top-left."""

    PDF_POINTS_TOP_LEFT = "pdf_points_top_left"


class ExtractionIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=1000)
    page_number: int | None = Field(default=None, ge=1)

    @field_validator("code")
    @classmethod
    def normalized_code(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Diagnostic code must not be empty.")
        return normalized

    @field_validator("message")
    @classmethod
    def sanitized_message(cls, value: str) -> str:
        sanitized = sanitize_error_message(value, max_length=1000)
        if sanitized is None or not sanitized.strip():
            raise ValueError("Diagnostic message must not be empty.")
        return sanitized


class ExtractionDiagnostic(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: DiagnosticCode
    message: str = Field(min_length=1, max_length=1000)
    page_number: int | None = Field(default=None, ge=1)

    @field_validator("message")
    @classmethod
    def sanitized_message(cls, value: str) -> str:
        sanitized = sanitize_error_message(value, max_length=1000)
        if sanitized is None or not sanitized.strip():
            raise ValueError("Diagnostic message must not be empty.")
        return sanitized


class ExtractionConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_document_id: str = Field(min_length=1, max_length=64)
    source_document_version_id: str | None = Field(default=None, max_length=64)
    languages: tuple[Literal["de", "en"], ...] = ("de", "en")
    ocr_mode: Literal["never", "auto", "always"] = "auto"
    coordinate_system: CoordinateSystem = CoordinateSystem.PDF_POINTS_TOP_LEFT
    source_page_count_hint: int | None = Field(default=None, ge=1)


class PDFExtractionMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_count: int | None = Field(default=None, ge=1)
    encrypted: bool | None = None
    title: str | None = Field(default=None, max_length=500)

    @field_validator("title")
    @classmethod
    def sanitized_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        sanitized = sanitize_error_message(value, max_length=500)
        return sanitized


class OCRExtractionMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    used: bool
    engine_name: str | None = Field(default=None, max_length=128)
    engine_version: str | None = Field(default=None, max_length=128)
    languages: tuple[Literal["de", "en"], ...] = ()
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("engine_name", "engine_version")
    @classmethod
    def sanitized_engine_metadata(cls, value: str | None) -> str | None:
        if value is None:
            return None
        sanitized = sanitize_error_message(value, max_length=128)
        return sanitized


class ParserExtractionMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=128)
    capabilities: ParserCapabilities | None = None

    @field_validator("name", "version")
    @classmethod
    def sanitized_parser_metadata(cls, value: str) -> str:
        sanitized = sanitize_error_message(value, max_length=128)
        if sanitized is None or not sanitized.strip():
            raise ValueError("Parser metadata must not be empty.")
        return sanitized


class ExtractionMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf: PDFExtractionMetadata | None = None
    ocr: OCRExtractionMetadata | None = None
    parser: ParserExtractionMetadata | None = None


class BoundingBox(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x0: float
    y0: float
    x1: float
    y1: float

    @field_validator("x0", "y0", "x1", "y1")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Bounding-box coordinates must be finite.")
        return value

    @model_validator(mode="after")
    def ordered(self) -> BoundingBox:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("Bounding box x1/y1 must be greater than or equal to x0/y0.")
        return self


class ContentBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1, max_length=128)
    block_type: ContentBlockType
    text: str
    reading_order_index: int = Field(ge=0)
    page_number: int = Field(ge=1)
    bounding_box: BoundingBox | None = None
    extraction_method: ExtractionMethod
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    parent_section_id: str | None = Field(default=None, max_length=128)
    heading_level: int | None = Field(default=None, ge=1, le=6)
    referenced_table_id: str | None = Field(default=None, max_length=128)
    referenced_figure_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def valid_element_reference(self) -> ContentBlock:
        if self.block_type == ContentBlockType.TABLE_REFERENCE and not self.referenced_table_id:
            raise ValueError("A table-reference block must reference a table.")
        if self.block_type == ContentBlockType.FIGURE_REFERENCE and not self.referenced_figure_id:
            raise ValueError("A figure-reference block must reference a figure.")
        if self.block_type != ContentBlockType.TABLE_REFERENCE and self.referenced_table_id:
            raise ValueError("Only table-reference blocks may reference tables.")
        if self.block_type != ContentBlockType.FIGURE_REFERENCE and self.referenced_figure_id:
            raise ValueError("Only figure-reference blocks may reference figures.")
        return self


class TableCell(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row: int = Field(ge=0)
    column: int = Field(ge=0)
    text: str
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)
    is_header: bool = False


class ExtractedTable(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    table_id: str = Field(min_length=1, max_length=128)
    page_number: int = Field(ge=1)
    reading_order_index: int = Field(ge=0)
    bounding_box: BoundingBox
    row_count: int = Field(ge=1)
    column_count: int = Field(ge=1)
    cells: tuple[TableCell, ...] = ()
    header_rows: tuple[int, ...] = ()
    caption: str | None = None
    markdown: str | None = None
    warnings: tuple[ExtractionIssue, ...] = ()


class ExtractedFigure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    figure_id: str = Field(min_length=1, max_length=128)
    page_number: int = Field(ge=1)
    reading_order_index: int = Field(ge=0)
    bounding_box: BoundingBox
    caption: str | None = None
    warnings: tuple[ExtractionIssue, ...] = ()


class ExtractedPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    width_points: float = Field(gt=0)
    height_points: float = Field(gt=0)
    rotation_degrees: int = 0
    status: PageExtractionStatus
    ocr_used: bool | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    ocr_languages: tuple[Literal["de", "en"], ...] = ()
    content_blocks: tuple[ContentBlock, ...] = ()
    tables: tuple[ExtractedTable, ...] = ()
    figures: tuple[ExtractedFigure, ...] = ()
    warnings: tuple[ExtractionIssue, ...] = ()

    @field_validator("width_points", "height_points")
    @classmethod
    def finite_page_dimension(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Page dimensions must be finite.")
        return value

    @field_validator("rotation_degrees")
    @classmethod
    def valid_rotation(cls, value: int) -> int:
        if value not in (0, 90, 180, 270):
            raise ValueError("Page rotation must be 0, 90, 180, or 270 degrees.")
        return value


class DocumentExtractionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_document_id: str = Field(min_length=1, max_length=64)
    source_document_version_id: str | None = Field(default=None, max_length=64)
    source_sha256: str
    parser_provider_name: str = Field(min_length=1, max_length=128)
    parser_provider_version: str = Field(min_length=1, max_length=128)
    extraction_configuration: ExtractionConfiguration
    extraction_metadata: ExtractionMetadata | None = None
    extraction_outcome: ExtractionOutcome | None = None
    diagnostics: tuple[ExtractionDiagnostic, ...] = ()
    source_page_count: int = Field(ge=1)
    extracted_page_count: int = Field(ge=0)
    processing_status: ExtractionDocumentStatus
    missing_page_numbers: tuple[int, ...] = ()
    failed_page_numbers: tuple[int, ...] = ()
    pages: tuple[ExtractedPage, ...] = ()
    warnings: tuple[ExtractionIssue, ...] = ()
    errors: tuple[ExtractionIssue, ...] = ()

    @field_validator("source_sha256")
    @classmethod
    def valid_sha256(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not SHA256_PATTERN.fullmatch(normalized):
            raise ValueError("source_sha256 must be exactly 64 lowercase hexadecimal characters.")
        return normalized

    @model_validator(mode="after")
    def derive_outcome(self) -> DocumentExtractionResult:
        if self.extraction_outcome is not None:
            return self
        if self.processing_status == ExtractionDocumentStatus.FAILED:
            object.__setattr__(self, "extraction_outcome", ExtractionOutcome.FAILED)
        elif self.processing_status in (
            ExtractionDocumentStatus.PARTIAL,
            ExtractionDocumentStatus.DEGRADED,
        ):
            object.__setattr__(self, "extraction_outcome", ExtractionOutcome.PARTIAL)
        elif self.warnings or self.diagnostics:
            object.__setattr__(
                self,
                "extraction_outcome",
                ExtractionOutcome.SUCCESS_WITH_WARNINGS,
            )
        else:
            object.__setattr__(self, "extraction_outcome", ExtractionOutcome.SUCCESS)
        return self


class ParserCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    digital_text: bool = False
    ocr: bool = False
    mixed_text_image: bool = False
    reading_order: bool = False
    structured_tables: bool = False
    figure_metadata: bool = False


# Backward-compatible descriptive aliases. They resolve to the existing canonical
# Pydantic models rather than creating duplicate extraction representations.
ExtractedDocument = DocumentExtractionResult
ExtractedElement = ContentBlock
ExtractedTableCell = TableCell


def validate_document_extraction_result(
    result: DocumentExtractionResult,
    *,
    expected_source_document_id: str | None = None,
    expected_source_document_version_id: str | None = None,
    expected_sha256: str | None = None,
    expected_source_page_count: int | None = None,
) -> DocumentExtractionResult:
    """Cross-field validation for a normalized extraction result.

    Bounding boxes use PDF_POINTS_TOP_LEFT: PDF points (72 points = 1 inch),
    origin at the top-left of the original page, and positive y increasing downward.
    Rotation is reported separately and never silently normalizes page dimensions.
    """

    from studyreg.providers.document_parser.exceptions import (
        InvalidExtractionResultError,
        SourceChecksumMismatchError,
        SourceDocumentMismatchError,
    )

    def raise_invalid(message: str) -> None:
        raise InvalidExtractionResultError(
            message,
            provider=result.parser_provider_name,
            error_code="INVALID_EXTRACTION_RESULT",
        )

    if result.source_document_id != result.extraction_configuration.source_document_id:
        raise SourceDocumentMismatchError(
            "Extraction source_document_id differs from its extraction configuration.",
            provider=result.parser_provider_name,
            error_code="SOURCE_DOCUMENT_MISMATCH",
        )
    if (
        result.source_document_version_id
        != result.extraction_configuration.source_document_version_id
    ):
        raise SourceDocumentMismatchError(
            "Extraction source_document_version_id differs from its extraction configuration.",
            provider=result.parser_provider_name,
            error_code="SOURCE_DOCUMENT_VERSION_MISMATCH",
        )
    if expected_source_document_id is not None and (
        result.source_document_id != expected_source_document_id
        or result.extraction_configuration.source_document_id != expected_source_document_id
    ):
        raise SourceDocumentMismatchError(
            "Extraction result has the wrong source document identity.",
            provider=result.parser_provider_name,
            error_code="SOURCE_DOCUMENT_MISMATCH",
        )
    if expected_source_document_version_id is not None and (
        result.source_document_version_id != expected_source_document_version_id
    ):
        raise SourceDocumentMismatchError(
            "Extraction result has the wrong source document version identity.",
            provider=result.parser_provider_name,
            error_code="SOURCE_DOCUMENT_VERSION_MISMATCH",
        )
    if expected_sha256 is not None:
        normalized = expected_sha256.strip().lower()
        if not SHA256_PATTERN.fullmatch(normalized):
            raise SourceChecksumMismatchError(
                "Expected source checksum is not a valid SHA-256.",
                provider=result.parser_provider_name,
                error_code="INVALID_EXPECTED_CHECKSUM",
            )
        if result.source_sha256 != normalized:
            raise SourceChecksumMismatchError(
                "Extraction result source checksum differs from the source PDF.",
                provider=result.parser_provider_name,
                error_code="SOURCE_CHECKSUM_MISMATCH",
            )
    if expected_source_page_count is not None:
        if (
            isinstance(expected_source_page_count, bool)
            or expected_source_page_count < 1
            or result.source_page_count != expected_source_page_count
        ):
            raise_invalid("Extraction source page count differs from the original PDF.")
    if (
        result.extraction_configuration.source_page_count_hint is not None
        and result.extraction_configuration.source_page_count_hint != result.source_page_count
    ):
        raise_invalid("Extraction page-count hint differs from the source page count.")
    for issue in (*result.warnings, *result.errors):
        if issue.page_number is not None and (
            issue.page_number < 1 or issue.page_number > result.source_page_count
        ):
            raise_invalid("Document warning or error references a page outside the source range.")
    if result.processing_status in (
        ExtractionDocumentStatus.PENDING,
        ExtractionDocumentStatus.PROCESSING,
    ):
        raise_invalid("Document pending or processing status is not a terminal extraction result.")

    expected_outcome: ExtractionOutcome
    if result.processing_status == ExtractionDocumentStatus.FAILED:
        expected_outcome = ExtractionOutcome.FAILED
    elif result.processing_status in (
        ExtractionDocumentStatus.PARTIAL,
        ExtractionDocumentStatus.DEGRADED,
    ):
        expected_outcome = ExtractionOutcome.PARTIAL
    elif result.warnings or result.diagnostics:
        expected_outcome = ExtractionOutcome.SUCCESS_WITH_WARNINGS
    else:
        expected_outcome = ExtractionOutcome.SUCCESS
    if result.extraction_outcome != expected_outcome:
        raise_invalid("Extraction outcome does not agree with document status and warnings.")

    for diagnostic in result.diagnostics:
        if diagnostic.page_number is not None and (
            diagnostic.page_number < 1 or diagnostic.page_number > result.source_page_count
        ):
            raise_invalid("Document diagnostic references a page outside the source range.")

    pages_by_number: dict[int, ExtractedPage] = {}
    previous_page_number = 0
    for page in result.pages:
        if page.status == PageExtractionStatus.PENDING:
            raise_invalid("Pending page status is not allowed in provider output.")
        if page.page_number < 1 or page.page_number > result.source_page_count:
            raise_invalid("Page number is outside the original PDF page range.")
        if page.page_number in pages_by_number:
            raise_invalid("Duplicate page numbers are not allowed.")
        if page.page_number <= previous_page_number:
            raise_invalid("Page entries must be ordered by ascending original page number.")
        previous_page_number = page.page_number
        pages_by_number[page.page_number] = page

    exact_missing = tuple(
        page_number
        for page_number in range(1, result.source_page_count + 1)
        if page_number not in pages_by_number
    )
    if result.missing_page_numbers != exact_missing:
        raise_invalid("Missing page numbers do not match the absent pages.")

    exact_failed = tuple(
        page.page_number for page in result.pages if page.status == PageExtractionStatus.FAILED
    )
    if result.failed_page_numbers != exact_failed:
        raise_invalid("Failed page numbers do not match failed extracted page entries.")
    if set(result.failed_page_numbers) & set(exact_missing):
        raise_invalid("A missing page cannot also be marked as an extracted failed page.")
    if len(set(result.missing_page_numbers)) != len(result.missing_page_numbers):
        raise_invalid("Missing page numbers must not contain duplicates.")
    if len(set(result.failed_page_numbers)) != len(result.failed_page_numbers):
        raise_invalid("Failed page numbers must not contain duplicates.")
    if tuple(sorted(result.missing_page_numbers)) != result.missing_page_numbers:
        raise_invalid("Missing page numbers must be ordered ascending.")
    if tuple(sorted(result.failed_page_numbers)) != result.failed_page_numbers:
        raise_invalid("Failed page numbers must be ordered ascending.")

    extracted_count = sum(
        1
        for page in result.pages
        if page.status in (PageExtractionStatus.COMPLETED, PageExtractionStatus.PARTIAL)
    )
    if result.extracted_page_count != extracted_count:
        raise_invalid("Extracted page count does not match the extracted page entries.")

    if result.processing_status == ExtractionDocumentStatus.COMPLETED:
        if (
            result.extracted_page_count != result.source_page_count
            or exact_missing
            or exact_failed
            or len(pages_by_number) != result.source_page_count
            or any(page.status != PageExtractionStatus.COMPLETED for page in result.pages)
        ):
            raise_invalid("Completed extraction cannot contain missing or failed pages.")
    elif result.processing_status in (
        ExtractionDocumentStatus.PARTIAL,
        ExtractionDocumentStatus.DEGRADED,
    ):
        if extracted_count == 0:
            raise_invalid("Partial or degraded extraction must contain usable extracted pages.")
        if (
            not exact_missing
            and not exact_failed
            and not any(page.status == PageExtractionStatus.PARTIAL for page in result.pages)
        ):
            raise_invalid(
                "Partial or degraded extraction must contain partial, failed or missing pages."
            )
    elif result.processing_status == ExtractionDocumentStatus.FAILED:
        if extracted_count != 0:
            raise_invalid("Failed extraction must contain zero usable extracted pages.")
        accounted = set(exact_missing) | set(exact_failed)
        if accounted != set(range(1, result.source_page_count + 1)):
            raise_invalid("Failed extraction must account for every source page.")

    block_ids: set[str] = set()
    table_ids: set[str] = set()
    figure_ids: set[str] = set()
    for page in result.pages:
        order_indexes: set[int] = set()
        for issue in page.warnings:
            if issue.page_number is not None and issue.page_number != page.page_number:
                raise_invalid("Page warning references a different containing page.")
        for block in page.content_blocks:
            if block.page_number != page.page_number:
                raise_invalid("Content block references a page different from its containing page.")
            if block.page_number > result.source_page_count:
                raise_invalid("Content block references a page outside the original PDF range.")
            if block.block_id in block_ids:
                raise_invalid("Duplicate block identifiers are not allowed.")
            block_ids.add(block.block_id)
            if block.reading_order_index in order_indexes:
                raise_invalid("Duplicate reading-order indexes are not allowed within a page.")
            order_indexes.add(block.reading_order_index)
            if block.bounding_box is not None:
                bbox = block.bounding_box
                if (
                    bbox.x0 < 0
                    or bbox.y0 < 0
                    or bbox.x1 > page.width_points
                    or bbox.y1 > page.height_points
                ):
                    raise_invalid("Content block bounding box exceeds its page coordinate bounds.")

        for table in page.tables:
            if table.reading_order_index in order_indexes:
                raise_invalid("Duplicate page-level reading-order indexes are not allowed.")
            order_indexes.add(table.reading_order_index)
            for issue in table.warnings:
                if issue.page_number is not None and issue.page_number != page.page_number:
                    raise_invalid("Table warning references a different containing page.")
            if table.table_id in table_ids:
                raise_invalid("Duplicate table identifiers are not allowed.")
            table_ids.add(table.table_id)
            if table.page_number != page.page_number:
                raise_invalid("Table references a page different from its containing page.")
            if table.page_number > result.source_page_count:
                raise_invalid("Table references a page outside the original PDF range.")
            bbox = table.bounding_box
            if (
                bbox.x0 < 0
                or bbox.y0 < 0
                or bbox.x1 > page.width_points
                or bbox.y1 > page.height_points
            ):
                raise_invalid("Table bounding box exceeds its page coordinate bounds.")

            seen_cells: set[tuple[int, int]] = set()
            occupied: set[tuple[int, int]] = set()
            for cell in table.cells:
                if cell.row >= table.row_count or cell.column >= table.column_count:
                    raise_invalid("Table cell index exceeds table dimensions.")
                if cell.row_span < 1 or cell.column_span < 1:
                    raise_invalid("Table cell spans must be positive.")
                if cell.row + cell.row_span > table.row_count:
                    raise_invalid("Table row span exceeds table dimensions.")
                if cell.column + cell.column_span > table.column_count:
                    raise_invalid("Table column span exceeds table dimensions.")
                if (cell.row, cell.column) in seen_cells:
                    raise_invalid("Duplicate table cell anchor coordinates are not allowed.")
                seen_cells.add((cell.row, cell.column))
                for row in range(cell.row, cell.row + cell.row_span):
                    for column in range(cell.column, cell.column + cell.column_span):
                        if (row, column) in occupied:
                            raise_invalid("Merged table cells overlap.")
                        occupied.add((row, column))
            for header_row in table.header_rows:
                if header_row < 0 or header_row >= table.row_count:
                    raise_invalid("Header row index exceeds table dimensions.")

        for figure in page.figures:
            if figure.reading_order_index in order_indexes:
                raise_invalid("Duplicate page-level reading-order indexes are not allowed.")
            order_indexes.add(figure.reading_order_index)
            for issue in figure.warnings:
                if issue.page_number is not None and issue.page_number != page.page_number:
                    raise_invalid("Figure warning references a different containing page.")
            if figure.figure_id in figure_ids:
                raise_invalid("Duplicate figure identifiers are not allowed.")
            figure_ids.add(figure.figure_id)
            if figure.page_number != page.page_number:
                raise_invalid("Figure references a page different from its containing page.")
            if figure.page_number > result.source_page_count:
                raise_invalid("Figure references a page outside the original PDF range.")
            bbox = figure.bounding_box
            if (
                bbox.x0 < 0
                or bbox.y0 < 0
                or bbox.x1 > page.width_points
                or bbox.y1 > page.height_points
            ):
                raise_invalid("Figure bounding box exceeds its page coordinate bounds.")
        table_ids_on_page = {table.table_id for table in page.tables}
        figure_ids_on_page = {figure.figure_id for figure in page.figures}
        for block in page.content_blocks:
            if block.referenced_table_id is not None and (
                block.referenced_table_id not in table_ids_on_page
            ):
                raise_invalid("Table-reference block does not resolve to a table on the same page.")
            if block.referenced_figure_id is not None and (
                block.referenced_figure_id not in figure_ids_on_page
            ):
                raise_invalid(
                    "Figure-reference block does not resolve to a figure on the same page."
                )

    return result
