"""Unit tests for the engine-independent document parser contract."""

from __future__ import annotations

import hashlib
import inspect
from pathlib import Path

import pytest
from pydantic import ValidationError

from studyreg.providers.document_parser import (
    BoundingBox,
    ContentBlockType,
    DiagnosticCode,
    DocumentParserProvider,
    ExtractedDocument,
    ExtractedElement,
    ExtractedTableCell,
    ExtractionConfiguration,
    ExtractionDiagnostic,
    ExtractionDocumentStatus,
    ExtractionIssue,
    ExtractionOutcome,
    InvalidExtractionResultError,
    MockDocumentParserProvider,
    PageExtractionStatus,
    TableCell,
    create_document_parser_provider,
)
from studyreg.providers.document_parser.exceptions import (
    DocumentParserConfigurationError,
    DocumentParserExecutionError,
    SourceChecksumMismatchError,
    SourceDocumentMismatchError,
    UnsupportedFileError,
    UnsupportedPDFError,
)
from studyreg.providers.document_parser.schemas import validate_document_extraction_result
from studyreg.services.document_extraction import DocumentExtractionService

pytestmark = pytest.mark.unit


def _config(source_id: str = "DOC-001", page_hint: int | None = 3) -> ExtractionConfiguration:
    return ExtractionConfiguration(
        source_document_id=source_id,
        source_document_version_id="VER-001",
        languages=("de", "en"),
        source_page_count_hint=page_hint,
    )


def _pdf(tmp_path: Path, content: bytes = b"%PDF-1.7\ntest fixture\n") -> tuple[Path, str]:
    path = tmp_path / "source.pdf"
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def _valid_result(tmp_path: Path, provider: MockDocumentParserProvider, page_count: int = 3):
    path, checksum = _pdf(tmp_path)
    config = _config(page_hint=page_count)
    result = provider.extract(path, config)
    return path, checksum, config, result


def test_protocol_conformance_and_explicit_factory() -> None:
    provider = MockDocumentParserProvider()
    assert isinstance(provider, DocumentParserProvider)
    assert provider.provider_name == "mock"
    assert provider.capabilities.digital_text

    assert create_document_parser_provider("mock", app_environment="test") is not provider
    with pytest.raises(DocumentParserConfigurationError, match="production"):
        create_document_parser_provider("mock", app_environment="production")
    with pytest.raises(DocumentParserConfigurationError, match="development"):
        create_document_parser_provider("mock", app_environment="development")
    with pytest.raises(DocumentParserConfigurationError, match="missing"):
        create_document_parser_provider("mock")
    with pytest.raises(DocumentParserConfigurationError, match="missing"):
        create_document_parser_provider("mock", app_environment=" ")
    with pytest.raises(DocumentParserConfigurationError, match="no silent fallback"):
        create_document_parser_provider("unknown", app_environment="test")
    with pytest.raises(DocumentParserConfigurationError, match="missing"):
        create_document_parser_provider(" ", app_environment="test")
    with pytest.raises(DocumentParserConfigurationError, match="explicit test"):
        create_document_parser_provider("mock", app_environment="unknown")


def test_backward_compatible_aliases_metadata_and_serialization(tmp_path: Path) -> None:
    _, _, _, result = _valid_result(tmp_path, MockDocumentParserProvider())

    assert ExtractedDocument is type(result)
    assert ExtractedElement is not None
    assert ExtractedTableCell is not None

    assert result.extraction_outcome == ExtractionOutcome.SUCCESS
    assert result.extraction_metadata is not None
    assert result.extraction_metadata.pdf is not None
    assert result.extraction_metadata.pdf.page_count == 3
    assert result.extraction_metadata.ocr is not None
    assert result.extraction_metadata.ocr.used is False
    assert result.extraction_metadata.parser is not None

    serialized = result.model_dump()
    restored = ExtractedDocument.model_validate(serialized)
    assert restored == result


def test_mock_is_deterministic_digital_text_german_english(tmp_path: Path) -> None:
    provider_a = MockDocumentParserProvider(page_count=3)
    provider_b = MockDocumentParserProvider(page_count=3)
    _, checksum, config, result_a = _valid_result(tmp_path, provider_a)
    path_b = tmp_path / "source.pdf"
    result_b = provider_b.extract(path_b, config)

    assert result_a == result_b
    assert result_a.source_sha256 == checksum
    assert result_a.processing_status == ExtractionDocumentStatus.COMPLETED
    assert result_a.extracted_page_count == 3
    assert any(
        "Prüfungsordnung" in block.text for page in result_a.pages for block in page.content_blocks
    )
    assert any(
        "standard period" in block.text for page in result_a.pages for block in page.content_blocks
    )
    assert [b.reading_order_index for b in result_a.pages[0].content_blocks] == [0, 1, 3, 4]
    assert result_a.pages[0].tables[0].reading_order_index == 2
    assert (
        result_a.pages[0].content_blocks[-1].referenced_table_id
        == result_a.pages[0].tables[0].table_id
    )
    assert not result_a.pages[0].content_blocks[-1].referenced_figure_id
    assert not provider_a.capabilities.mixed_text_image


def test_mock_structured_table_merged_cells_and_heading_hierarchy(tmp_path: Path) -> None:
    _, _, _, result = _valid_result(tmp_path, MockDocumentParserProvider())
    page = result.pages[0]
    assert page.content_blocks[0].block_type == ContentBlockType.HEADING
    assert page.content_blocks[0].heading_level == 1
    table = page.tables[0]
    assert table.row_count == 3
    assert table.column_count == 3
    assert table.header_rows == (0,)
    assert any(cell.row_span == 2 for cell in table.cells)
    assert any(cell.column_span == 2 for cell in table.cells)
    assert table.markdown is not None


def test_partial_and_complete_failure(tmp_path: Path) -> None:
    partial_path, partial_checksum = _pdf(tmp_path, b"%PDF-partial")
    partial_config = _config(page_hint=3)
    partial = MockDocumentParserProvider(page_count=3, scenario="partial").extract(
        partial_path, partial_config
    )
    assert partial.processing_status == ExtractionDocumentStatus.PARTIAL
    assert partial.missing_page_numbers == ()
    assert partial.pages[1].status == PageExtractionStatus.PARTIAL
    assert partial.extracted_page_count == 3
    validate_document_extraction_result(
        partial,
        expected_source_document_id="DOC-001",
        expected_sha256=partial_checksum,
        expected_source_page_count=3,
    )

    failed_path, failed_checksum = _pdf(tmp_path, b"%PDF-failed")
    failed = MockDocumentParserProvider(page_count=3, scenario="failed").extract(
        failed_path, partial_config
    )
    assert failed.processing_status == ExtractionDocumentStatus.FAILED
    assert failed.extracted_page_count == 0
    assert failed.missing_page_numbers == (1, 2, 3)
    validate_document_extraction_result(
        failed,
        expected_source_document_id="DOC-001",
        expected_sha256=failed_checksum,
        expected_source_page_count=3,
    )

    with pytest.raises(DocumentParserExecutionError, match="failure"):
        MockDocumentParserProvider(scenario="provider_error").extract(failed_path, partial_config)


def test_service_preserves_checksum_identity_and_no_pdf_modification(tmp_path: Path) -> None:
    path, checksum = _pdf(tmp_path)
    before = path.read_bytes()
    service = DocumentExtractionService(MockDocumentParserProvider(page_count=3))
    outcome = service.extract(
        source_path=path,
        source_document_id="DOC-001",
        source_document_version_id="VER-001",
        expected_sha256=checksum,
        source_page_count=3,
        extraction_configuration=_config(page_hint=3),
    )
    assert outcome.status == ExtractionDocumentStatus.COMPLETED
    assert outcome.outcome == ExtractionOutcome.SUCCESS
    assert outcome.extraction.source_sha256 == checksum
    assert path.read_bytes() == before


def test_parser_service_has_no_database_transaction_boundary() -> None:
    parameters = inspect.signature(DocumentExtractionService.extract).parameters
    assert "session" not in parameters
    assert "transaction" not in parameters
    service = DocumentExtractionService(MockDocumentParserProvider())
    assert not hasattr(service, "_session")
    assert not hasattr(service, "_transaction")


def test_service_rejects_wrong_checksum_and_identity(tmp_path: Path) -> None:
    path, _ = _pdf(tmp_path)
    service = DocumentExtractionService(MockDocumentParserProvider(page_count=3))
    with pytest.raises(SourceChecksumMismatchError, match="checksum"):
        service.extract(
            source_path=path,
            source_document_id="DOC-001",
            source_document_version_id="VER-001",
            expected_sha256="0" * 64,
            source_page_count=3,
        )

    with pytest.raises(SourceDocumentMismatchError, match="document"):
        service.extract(
            source_path=path,
            source_document_id="DOC-WRONG",
            source_document_version_id="VER-001",
            expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            source_page_count=3,
            extraction_configuration=_config("DOC-001", page_hint=3),
        )

    mismatched_version_config = ExtractionConfiguration(
        source_document_id="DOC-001",
        source_document_version_id="VER-OTHER",
        source_page_count_hint=3,
    )
    with pytest.raises(SourceDocumentMismatchError, match="version"):
        service.extract(
            source_path=path,
            source_document_id="DOC-001",
            source_document_version_id="VER-001",
            expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            source_page_count=3,
            extraction_configuration=mismatched_version_config,
        )


def test_missing_duplicate_page_and_duplicate_block_validation(tmp_path: Path) -> None:
    _, checksum, config, result = _valid_result(tmp_path, MockDocumentParserProvider())
    duplicate_page = result.model_copy(
        update={"pages": (result.pages[0], result.pages[0])},
        deep=True,
    )
    with pytest.raises(InvalidExtractionResultError, match="Duplicate page"):
        validate_document_extraction_result(
            duplicate_page,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_block = result.model_copy(deep=True)
    pages = list(bad_block.pages)
    first_blocks = list(pages[0].content_blocks)
    first_blocks[1] = first_blocks[1].model_copy(update={"block_id": first_blocks[0].block_id})
    pages[0] = pages[0].model_copy(update={"content_blocks": tuple(first_blocks)})
    bad_block = bad_block.model_copy(update={"pages": tuple(pages)})
    with pytest.raises(InvalidExtractionResultError, match="Duplicate block"):
        validate_document_extraction_result(
            bad_block,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_invalid_page_reference_bbox_reading_order_and_tables(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())
    bad_page = result.model_copy(
        update={
            "pages": (result.pages[0].model_copy(update={"page_number": 99}),) + result.pages[1:]
        },
        deep=True,
    )
    with pytest.raises(InvalidExtractionResultError, match="outside"):
        validate_document_extraction_result(
            bad_page,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_bbox_result = result.model_copy(deep=True)
    bad_bbox = (
        bad_bbox_result.pages[0]
        .content_blocks[0]
        .model_copy(update={"bounding_box": BoundingBox(x0=0, y0=0, x1=999, y1=10)})
    )
    bad_page_obj = bad_bbox_result.pages[0].model_copy(
        update={"content_blocks": (bad_bbox,) + bad_bbox_result.pages[0].content_blocks[1:]}
    )
    bad_bbox_result = bad_bbox_result.model_copy(
        update={"pages": (bad_page_obj,) + bad_bbox_result.pages[1:]}
    )
    with pytest.raises(InvalidExtractionResultError, match="bounding box"):
        validate_document_extraction_result(
            bad_bbox_result,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_order_page = result.pages[0].model_copy(
        update={
            "content_blocks": (
                result.pages[0].content_blocks[0],
                result.pages[0].content_blocks[1].model_copy(update={"reading_order_index": 0}),
            )
        }
    )
    bad_order = result.model_copy(
        update={"pages": (bad_order_page,) + result.pages[1:]},
    )
    with pytest.raises(InvalidExtractionResultError, match="reading-order"):
        validate_document_extraction_result(
            bad_order,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_table_page = result.pages[0].model_copy(
        update={
            "tables": (
                result.pages[0]
                .tables[0]
                .model_copy(update={"cells": (TableCell(row=3, column=0, text="bad"),)}),
            )
        }
    )
    bad_table = result.model_copy(update={"pages": (bad_table_page,) + result.pages[1:]})
    with pytest.raises(InvalidExtractionResultError, match="dimensions"):
        validate_document_extraction_result(
            bad_table,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_bounding_box_rejects_nan_inf_and_reversed_edges() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError, match="finite"):
            BoundingBox(x0=0, y0=0, x1=bad, y1=10)
    with pytest.raises(ValidationError, match="greater than"):
        BoundingBox(x0=20, y0=20, x1=10, y1=10)


def test_wrong_status_missing_and_checksum_validation(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())
    wrong_status = result.model_copy(
        update={
            "processing_status": ExtractionDocumentStatus.COMPLETED,
            "missing_page_numbers": (2,),
            "pages": (result.pages[0], result.pages[2]),
            "extracted_page_count": 2,
        }
    )
    with pytest.raises(InvalidExtractionResultError, match="Completed"):
        validate_document_extraction_result(
            wrong_status,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    with pytest.raises(SourceChecksumMismatchError, match="checksum"):
        validate_document_extraction_result(
            result,
            expected_sha256="f" * 64,
            expected_source_page_count=3,
        )


def test_pending_terminal_statuses_are_rejected(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())
    pending_document = result.model_copy(
        update={"processing_status": ExtractionDocumentStatus.PENDING}
    )
    with pytest.raises(InvalidExtractionResultError, match="pending or processing"):
        validate_document_extraction_result(
            pending_document,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    pending_page = result.model_copy(
        update={
            "pages": (result.pages[0].model_copy(update={"status": PageExtractionStatus.PENDING}),)
            + result.pages[1:]
        }
    )
    with pytest.raises(InvalidExtractionResultError, match="Pending page"):
        validate_document_extraction_result(
            pending_page,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_failed_and_mixed_terminal_page_semantics(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())

    failed_page = result.model_copy(
        update={
            "processing_status": ExtractionDocumentStatus.PARTIAL,
            "extraction_outcome": ExtractionOutcome.PARTIAL,
            "failed_page_numbers": (2,),
            "extracted_page_count": 2,
            "pages": (
                result.pages[0],
                result.pages[1].model_copy(update={"status": PageExtractionStatus.FAILED}),
                result.pages[2],
            ),
        }
    )
    validate_document_extraction_result(
        failed_page,
        expected_sha256=checksum,
        expected_source_page_count=3,
    )

    all_failed_pages = tuple(
        page.model_copy(update={"status": PageExtractionStatus.FAILED}) for page in result.pages
    )
    all_failed = result.model_copy(
        update={
            "processing_status": ExtractionDocumentStatus.FAILED,
            "extraction_outcome": ExtractionOutcome.FAILED,
            "extracted_page_count": 0,
            "missing_page_numbers": (),
            "failed_page_numbers": (1, 2, 3),
            "pages": all_failed_pages,
        }
    )
    validate_document_extraction_result(
        all_failed,
        expected_sha256=checksum,
        expected_source_page_count=3,
    )

    all_absent = result.model_copy(
        update={
            "processing_status": ExtractionDocumentStatus.FAILED,
            "extraction_outcome": ExtractionOutcome.FAILED,
            "extracted_page_count": 0,
            "missing_page_numbers": (1, 2, 3),
            "failed_page_numbers": (),
            "pages": (),
        }
    )
    validate_document_extraction_result(
        all_absent,
        expected_sha256=checksum,
        expected_source_page_count=3,
    )

    mixed = result.model_copy(
        update={
            "processing_status": ExtractionDocumentStatus.FAILED,
            "extraction_outcome": ExtractionOutcome.FAILED,
            "extracted_page_count": 0,
            "missing_page_numbers": (2, 3),
            "failed_page_numbers": (1,),
            "pages": (result.pages[0].model_copy(update={"status": PageExtractionStatus.FAILED}),),
        }
    )
    validate_document_extraction_result(
        mixed,
        expected_sha256=checksum,
        expected_source_page_count=3,
    )


def test_invalid_counts_hint_warnings_and_page_order(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())

    invalid_count = result.model_copy(update={"extracted_page_count": 99})
    with pytest.raises(InvalidExtractionResultError, match="page count"):
        validate_document_extraction_result(
            invalid_count,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    mismatched_hint = result.model_copy(
        update={
            "extraction_configuration": result.extraction_configuration.model_copy(
                update={"source_page_count_hint": 2}
            )
        }
    )
    with pytest.raises(InvalidExtractionResultError, match="page-count hint"):
        validate_document_extraction_result(
            mismatched_hint,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_warning = result.model_copy(
        update={
            "warnings": (ExtractionIssue(code="BAD_PAGE", message="Bad page", page_number=99),),
            "extraction_outcome": ExtractionOutcome.SUCCESS_WITH_WARNINGS,
        }
    )
    with pytest.raises(InvalidExtractionResultError, match="outside"):
        validate_document_extraction_result(
            bad_warning,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    unordered = result.model_copy(
        update={"pages": (result.pages[1], result.pages[0], result.pages[2])}
    )
    with pytest.raises(InvalidExtractionResultError, match="ascending"):
        validate_document_extraction_result(
            unordered,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_reading_order_references_resolve_same_page(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())

    duplicate_table_order = result.model_copy(deep=True)
    first_page = duplicate_table_order.pages[0]
    duplicate_page = first_page.model_copy(
        update={"tables": (first_page.tables[0].model_copy(update={"reading_order_index": 1}),)}
    )
    duplicate_table_order = duplicate_table_order.model_copy(
        update={"pages": (duplicate_page,) + duplicate_table_order.pages[1:]}
    )
    with pytest.raises(InvalidExtractionResultError, match="reading-order"):
        validate_document_extraction_result(
            duplicate_table_order,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )

    bad_reference = result.model_copy(deep=True)
    first_page = bad_reference.pages[0]
    bad_blocks = tuple(
        block.model_copy(update={"referenced_table_id": "tbl-p999"})
        if block.block_type == ContentBlockType.TABLE_REFERENCE
        else block
        for block in first_page.content_blocks
    )
    bad_page = first_page.model_copy(update={"content_blocks": bad_blocks})
    bad_reference = bad_reference.model_copy(
        update={"pages": (bad_page,) + bad_reference.pages[1:]}
    )
    with pytest.raises(InvalidExtractionResultError, match="same page"):
        validate_document_extraction_result(
            bad_reference,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_typed_diagnostics_sanitization_and_out_of_range(tmp_path: Path) -> None:
    _, checksum, _, result = _valid_result(tmp_path, MockDocumentParserProvider())

    diagnostic = ExtractionDiagnostic(
        code=DiagnosticCode.PARSER_TIMEOUT,
        message=r"Timed out at C:\Users\admin\secret.pdf",
    )
    assert "<redacted-path>" in diagnostic.message

    diagnosed = result.model_copy(
        update={
            "warnings": (),
            "diagnostics": (diagnostic,),
            "extraction_outcome": ExtractionOutcome.SUCCESS_WITH_WARNINGS,
        }
    )
    validate_document_extraction_result(
        diagnosed,
        expected_sha256=checksum,
        expected_source_page_count=3,
    )

    bad_diagnostic = diagnostic.model_copy(update={"page_number": 99})
    bad_result = result.model_copy(
        update={
            "diagnostics": (bad_diagnostic,),
            "extraction_outcome": ExtractionOutcome.SUCCESS_WITH_WARNINGS,
        }
    )
    with pytest.raises(InvalidExtractionResultError, match="diagnostic"):
        validate_document_extraction_result(
            bad_result,
            expected_sha256=checksum,
            expected_source_page_count=3,
        )


def test_general_unsupported_file_and_pdf_specific_exception_inheritance() -> None:
    unsupported_pdf = UnsupportedPDFError(
        "The PDF parser does not support this PDF.",
        provider="mock",
        error_code="UNSUPPORTED_PDF",
    )
    unsupported_non_pdf = UnsupportedFileError(
        "Only PDF source files are supported.",
        provider="mock",
        error_code="UNSUPPORTED_FILE",
    )

    assert isinstance(unsupported_pdf, UnsupportedFileError)
    assert isinstance(unsupported_pdf, UnsupportedPDFError)
    assert isinstance(unsupported_non_pdf, UnsupportedFileError)
    assert not isinstance(unsupported_non_pdf, UnsupportedPDFError)

    try:
        raise unsupported_pdf
    except UnsupportedPDFError:
        caught_pdf_specific = True
    else:
        caught_pdf_specific = False

    try:
        raise unsupported_pdf
    except UnsupportedFileError:
        caught_general = True
    else:
        caught_general = False

    try:
        raise unsupported_non_pdf
    except UnsupportedPDFError:
        caught_non_pdf_as_pdf = True
    except UnsupportedFileError:
        caught_non_pdf_as_pdf = False

    assert caught_pdf_specific
    assert caught_general
    assert not caught_non_pdf_as_pdf
