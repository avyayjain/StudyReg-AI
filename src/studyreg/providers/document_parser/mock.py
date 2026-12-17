"""Deterministic engine-free mock document parser provider."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from studyreg.providers.document_parser.exceptions import (
    DocumentParserConfigurationError,
    DocumentParserExecutionError,
)
from studyreg.providers.document_parser.schemas import (
    BoundingBox,
    ContentBlock,
    ContentBlockType,
    DiagnosticCode,
    DocumentExtractionResult,
    ExtractedPage,
    ExtractedTable,
    ExtractionConfiguration,
    ExtractionDiagnostic,
    ExtractionDocumentStatus,
    ExtractionIssue,
    ExtractionMetadata,
    ExtractionMethod,
    ExtractionOutcome,
    OCRExtractionMetadata,
    PageExtractionStatus,
    ParserCapabilities,
    ParserExtractionMetadata,
    PDFExtractionMetadata,
    TableCell,
)


class MockDocumentParserProvider:
    """Offline test provider for digital, partial, and failed extraction outcomes."""

    def __init__(
        self,
        *,
        page_count: int = 3,
        scenario: Literal["digital", "partial", "failed", "provider_error"] = "digital",
    ) -> None:
        if isinstance(page_count, bool) or page_count < 1:
            raise DocumentParserConfigurationError("Mock page_count must be positive.")
        if scenario not in ("digital", "partial", "failed", "provider_error"):
            raise DocumentParserConfigurationError("Unsupported mock parser scenario.")
        self._page_count = page_count
        self._scenario = scenario

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def provider_version(self) -> str:
        return "1.0.0"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(
            digital_text=True,
            ocr=False,
            mixed_text_image=False,
            reading_order=True,
            structured_tables=True,
            figure_metadata=False,
        )

    def extract(
        self,
        source_path: Path,
        extraction_configuration: ExtractionConfiguration,
    ) -> DocumentExtractionResult:
        if not isinstance(source_path, Path):
            source_path = Path(source_path)
        if not source_path.is_file():
            raise DocumentParserExecutionError(
                "Source PDF does not exist.",
                provider=self.provider_name,
                error_code="SOURCE_PDF_MISSING",
            )
        if self._scenario == "provider_error":
            raise DocumentParserExecutionError(
                "Mock parser execution failure.",
                provider=self.provider_name,
                error_code="MOCK_PARSER_FAILURE",
            )

        sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
        source_page_count = (
            extraction_configuration.source_page_count_hint
            if extraction_configuration.source_page_count_hint is not None
            else self._page_count
        )
        extraction_metadata = ExtractionMetadata(
            pdf=PDFExtractionMetadata(
                page_count=source_page_count,
                encrypted=False,
                title="Deterministic mock PDF",
            ),
            ocr=OCRExtractionMetadata(
                used=False,
                engine_name=None,
                engine_version=None,
                languages=(),
                confidence=None,
            ),
            parser=ParserExtractionMetadata(
                name=self.provider_name,
                version=self.provider_version,
                capabilities=self.capabilities,
            ),
        )

        if self._scenario == "failed":
            return DocumentExtractionResult(
                source_document_id=extraction_configuration.source_document_id,
                source_document_version_id=extraction_configuration.source_document_version_id,
                source_sha256=sha256,
                parser_provider_name=self.provider_name,
                parser_provider_version=self.provider_version,
                extraction_configuration=extraction_configuration,
                source_page_count=source_page_count,
                extracted_page_count=0,
                processing_status=ExtractionDocumentStatus.FAILED,
                extraction_outcome=ExtractionOutcome.FAILED,
                extraction_metadata=extraction_metadata,
                diagnostics=(
                    ExtractionDiagnostic(
                        code=DiagnosticCode.EXTRACTION_FAILURE,
                        message="Complete mock parser failure.",
                    ),
                ),
                missing_page_numbers=tuple(range(1, source_page_count + 1)),
                failed_page_numbers=(),
                pages=(),
                errors=(
                    ExtractionIssue(
                        code="MOCK_COMPLETE_FAILURE", message="Complete mock parser failure."
                    ),
                ),
            )

        pages: list[ExtractedPage] = []
        for page_number in range(1, source_page_count + 1):
            heading = ContentBlock(
                block_id=f"blk-p{page_number}-001",
                block_type=ContentBlockType.HEADING,
                text="Prüfungsordnung — Examination Regulations"
                if page_number == 1
                else f"Abschnitt {page_number}",
                reading_order_index=0,
                page_number=page_number,
                bounding_box=BoundingBox(x0=54, y0=54, x1=540, y1=82),
                extraction_method=ExtractionMethod.NATIVE_TEXT,
                confidence=1.0,
                heading_level=1,
            )
            paragraph = ContentBlock(
                block_id=f"blk-p{page_number}-002",
                block_type=ContentBlockType.PARAGRAPH,
                text="Die Regelstudienzeit beträgt sechs Semester."
                if page_number == 1
                else "The standard period of study is six semesters.",
                reading_order_index=1,
                page_number=page_number,
                bounding_box=BoundingBox(x0=54, y0=104, x1=540, y1=150),
                extraction_method=ExtractionMethod.NATIVE_TEXT,
                confidence=1.0,
            )
            subsequent_text = ContentBlock(
                block_id=f"blk-p{page_number}-003",
                block_type=ContentBlockType.PARAGRAPH,
                text="Nach der Tabelle folgen weitere Prüfungsinformationen."
                if page_number == 1
                else "Further examination information follows.",
                reading_order_index=3,
                page_number=page_number,
                bounding_box=BoundingBox(x0=54, y0=340, x1=540, y1=380),
                extraction_method=ExtractionMethod.NATIVE_TEXT,
                confidence=1.0,
            )
            tables: tuple[ExtractedTable, ...] = ()
            if page_number == 1:
                tables = (
                    ExtractedTable(
                        table_id="tbl-p1-001",
                        page_number=1,
                        reading_order_index=2,
                        bounding_box=BoundingBox(x0=54, y0=180, x1=540, y1=320),
                        row_count=3,
                        column_count=3,
                        cells=(
                            TableCell(
                                row=0,
                                column=0,
                                text="Modul",
                                row_span=1,
                                column_span=1,
                                is_header=True,
                            ),
                            TableCell(
                                row=0,
                                column=1,
                                text="ECTS",
                                row_span=1,
                                column_span=1,
                                is_header=True,
                            ),
                            TableCell(
                                row=0,
                                column=2,
                                text="Semester",
                                row_span=1,
                                column_span=1,
                                is_header=True,
                            ),
                            TableCell(
                                row=1, column=0, text="Bachelorarbeit", row_span=2, column_span=1
                            ),
                            TableCell(row=1, column=1, text="12", row_span=1, column_span=1),
                            TableCell(row=1, column=2, text="6", row_span=1, column_span=1),
                            TableCell(row=2, column=1, text="8", row_span=1, column_span=2),
                        ),
                        header_rows=(0,),
                        markdown=(
                            "| Modul | ECTS | Semester |\n"
                            "|---|---|---|\n"
                            "| Bachelorarbeit | 12 | 6 |\n"
                            "| | 8 |  |"
                        ),
                    ),
                )
            content_blocks = (heading, paragraph)
            if page_number == 1:
                table_reference = ContentBlock(
                    block_id="blk-p1-004",
                    block_type=ContentBlockType.TABLE_REFERENCE,
                    text="Table 1",
                    reading_order_index=4,
                    page_number=1,
                    extraction_method=ExtractionMethod.NATIVE_TEXT,
                    referenced_table_id="tbl-p1-001",
                )
                content_blocks = (heading, paragraph, subsequent_text, table_reference)
            else:
                content_blocks = (heading, paragraph, subsequent_text)
            pages.append(
                ExtractedPage(
                    page_number=page_number,
                    width_points=595.0,
                    height_points=842.0,
                    rotation_degrees=0,
                    ocr_used=False,
                    ocr_confidence=None,
                    ocr_languages=(),
                    status=(
                        PageExtractionStatus.PARTIAL
                        if self._scenario == "partial" and page_number == 2
                        else PageExtractionStatus.COMPLETED
                    ),
                    content_blocks=content_blocks,
                    tables=tables,
                )
            )

        status = (
            ExtractionDocumentStatus.PARTIAL
            if self._scenario == "partial"
            else ExtractionDocumentStatus.COMPLETED
        )
        return DocumentExtractionResult(
            source_document_id=extraction_configuration.source_document_id,
            source_document_version_id=extraction_configuration.source_document_version_id,
            source_sha256=sha256,
            parser_provider_name=self.provider_name,
            parser_provider_version=self.provider_version,
            extraction_configuration=extraction_configuration,
            source_page_count=source_page_count,
            extracted_page_count=len(pages),
            processing_status=status,
            extraction_metadata=extraction_metadata,
            extraction_outcome=(
                ExtractionOutcome.PARTIAL
                if self._scenario == "partial"
                else ExtractionOutcome.SUCCESS
            ),
            diagnostics=(
                (
                    ExtractionDiagnostic(
                        code=DiagnosticCode.PARTIAL_EXTRACTION,
                        message="One mock page is partially extracted.",
                        page_number=2,
                    ),
                )
                if self._scenario == "partial"
                else ()
            ),
            missing_page_numbers=(),
            failed_page_numbers=(),
            pages=tuple(pages),
            warnings=(
                (
                    ExtractionIssue(
                        code="MOCK_PARTIAL_PAGE",
                        message="One mock page is partially extracted.",
                        page_number=2,
                    ),
                )
                if self._scenario == "partial"
                else ()
            ),
        )
