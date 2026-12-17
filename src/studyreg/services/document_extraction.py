"""Injected document extraction orchestration without database or worker lifecycle control."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from studyreg.providers.document_parser.base import DocumentParserProvider
from studyreg.providers.document_parser.exceptions import (
    DocumentParserExecutionError,
    SourceChecksumMismatchError,
    SourceDocumentMismatchError,
)
from studyreg.providers.document_parser.schemas import (
    DocumentExtractionResult,
    ExtractionConfiguration,
    ExtractionDocumentStatus,
    ExtractionOutcome,
    validate_document_extraction_result,
)


@dataclass(frozen=True, slots=True)
class DocumentExtractionOutcome:
    extraction: DocumentExtractionResult
    missing_page_numbers: tuple[int, ...]
    failed_page_numbers: tuple[int, ...]
    status: ExtractionDocumentStatus
    outcome: ExtractionOutcome


class DocumentExtractionService:
    """Validate and invoke an injected parser while preserving source identity."""

    def __init__(self, provider: DocumentParserProvider) -> None:
        if not isinstance(provider, DocumentParserProvider):
            raise TypeError("provider must implement DocumentParserProvider.")
        self._provider = provider

    def extract(
        self,
        *,
        source_path: Path,
        source_document_id: str,
        source_document_version_id: str | None,
        expected_sha256: str,
        source_page_count: int,
        extraction_configuration: ExtractionConfiguration | None = None,
    ) -> DocumentExtractionOutcome:
        if not isinstance(source_path, Path):
            source_path = Path(source_path)
        if not source_path.is_file():
            raise DocumentParserExecutionError(
                "Source PDF does not exist.",
                provider=self._provider.provider_name,
                error_code="SOURCE_PDF_MISSING",
            )
        if isinstance(source_page_count, bool) or source_page_count < 1:
            raise DocumentParserExecutionError(
                "Source PDF page count must be positive.",
                provider=self._provider.provider_name,
                error_code="INVALID_SOURCE_PAGE_COUNT",
            )

        actual_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
        normalized_expected = expected_sha256.strip().lower()
        if actual_sha256 != normalized_expected:
            raise SourceChecksumMismatchError(
                "Source PDF checksum differs from the registered document.",
                provider=self._provider.provider_name,
                error_code="SOURCE_CHECKSUM_MISMATCH",
            )

        config = extraction_configuration or ExtractionConfiguration(
            source_document_id=source_document_id,
            source_document_version_id=source_document_version_id,
        )
        if config.source_document_id != source_document_id:
            raise SourceDocumentMismatchError(
                "Extraction configuration source_document_id is inconsistent.",
                provider=self._provider.provider_name,
                error_code="SOURCE_DOCUMENT_MISMATCH",
            )
        if config.source_document_version_id != source_document_version_id:
            raise SourceDocumentMismatchError(
                "Extraction configuration source_document_version_id is inconsistent.",
                provider=self._provider.provider_name,
                error_code="SOURCE_DOCUMENT_VERSION_MISMATCH",
            )

        result = self._provider.extract(source_path, config)
        validated = validate_document_extraction_result(
            result,
            expected_source_document_id=source_document_id,
            expected_source_document_version_id=source_document_version_id,
            expected_sha256=actual_sha256,
            expected_source_page_count=source_page_count,
        )
        if hashlib.sha256(source_path.read_bytes()).hexdigest() != actual_sha256:
            raise SourceChecksumMismatchError(
                "Source PDF changed during extraction.",
                provider=self._provider.provider_name,
                error_code="SOURCE_CHECKSUM_CHANGED",
            )

        return DocumentExtractionOutcome(
            extraction=validated,
            missing_page_numbers=validated.missing_page_numbers,
            failed_page_numbers=validated.failed_page_numbers,
            status=validated.processing_status,
            outcome=validated.extraction_outcome or ExtractionOutcome.FAILED,
        )
