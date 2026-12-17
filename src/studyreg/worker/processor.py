"""Document processor protocol, typed results, and Stage 2C-C3 placeholder processor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from studyreg.ingestion.chunking import ChunkingResult, chunk_reconstructed_document
from studyreg.ingestion.reconstruction import ReconstructedDocument, reconstruct_document
from studyreg.models.enums import ExtractionMethod, IngestionJobType, ProcessingStatus
from studyreg.providers.document_parser import (
    ExtractionConfiguration,
    MockDocumentParserProvider,
)
from studyreg.providers.embeddings.mock import MockEmbeddingProvider
from studyreg.services.document_extraction import DocumentExtractionService
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.png import build_minimal_valid_png_bytes
from studyreg.worker.context import JobExecutionContext
from studyreg.worker.exceptions import ProcessorExecutionError


@dataclass(frozen=True, slots=True)
class StagedPageSpec:
    """Identifies one promoted PNG preview page inside `generations/{job_id}/`."""

    page_number: int
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class DerivedPageRecord:
    """Minimal structured per-page output produced before full Phase 1 extractors land."""

    page_number: int
    extraction_method: ExtractionMethod = ExtractionMethod.PENDING
    extracted_text: str | None = None
    extraction_metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ProcessorExecutionResult:
    """Validated outcome returned by a DocumentProcessor prior to Transaction C."""

    target_status: ProcessingStatus
    page_count: int
    promoted_pages: tuple[StagedPageSpec, ...]
    page_records: tuple[DerivedPageRecord, ...] = ()
    reconstructed: ReconstructedDocument | None = None
    chunking: ChunkingResult | None = None
    embedding_vectors: tuple[tuple[float, ...], ...] = ()
    embedding_model_name: str | None = None
    warning_count: int = 0
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.target_status not in (ProcessingStatus.COMPLETED, ProcessingStatus.PARTIAL):
            raise ProcessorExecutionError(
                "Processor target_status must be 'completed' or 'partial'.",
                error_code="PERMANENT_VALIDATION_ERROR",
                retryable=False,
            )
        if isinstance(self.page_count, bool) or self.page_count <= 0:
            raise ProcessorExecutionError(
                "Processor page_count must be a positive integer.",
                error_code="PERMANENT_VALIDATION_ERROR",
                retryable=False,
            )


@runtime_checkable
class DocumentProcessor(Protocol):
    """Protocol implemented by ingestion/repair pipelines executed inside worker leases."""

    def process(
        self,
        context: JobExecutionContext,
        *,
        storage: LocalDocumentStorage,
    ) -> ProcessorExecutionResult:
        """Execute Flow A/B/C work cleanly outside any open database transaction."""


class NoOpPlaceholderProcessor:
    """Explicit dev/test-only processor generating valid minimal 1x1 PNG fixtures.

    NOTE: This placeholder is strictly limited to development and integration testing of
    the lease-fenced worker loop and does NOT render PDF pages, run OCR, or extract text.
    """

    def __init__(self, *, placeholder_pages: int = 1) -> None:
        if isinstance(placeholder_pages, bool) or placeholder_pages < 1:
            raise ValueError("placeholder_pages must be a positive integer.")
        self._placeholder_pages = placeholder_pages

    def process(
        self,
        context: JobExecutionContext,
        *,
        storage: LocalDocumentStorage,
    ) -> ProcessorExecutionResult:
        """Stage and promote placeholder PNG generation without PDF/OCR dependencies."""
        context.check_active_or_raise()

        verification = storage.verify_permanent_file(
            context.source_storage_key,
            expected_sha256=context.source_sha256,
        )
        if not verification.exists:
            raise ProcessorExecutionError(
                "Permanent source PDF does not exist before processing.",
                error_code="SOURCE_PDF_MISSING",
                retryable=False,
            )
        if not verification.checksum_matches:
            raise ProcessorExecutionError(
                "Permanent source PDF SHA-256 verification failed.",
                error_code="SOURCE_PDF_CHECKSUM_MISMATCH",
                retryable=False,
            )

        page_total = (
            context.expected_page_count
            if context.job_type == IngestionJobType.PREVIEW_REPAIR
            and context.expected_page_count is not None
            and context.expected_page_count > 0
            else self._placeholder_pages
        )

        promoted: list[StagedPageSpec] = []
        records: list[DerivedPageRecord] = []
        placeholder_png = build_minimal_valid_png_bytes()

        for page_num in range(1, page_total + 1):
            context.check_active_or_raise()
            staged = storage.stage_page_preview(
                context.job_id,
                page_num,
                placeholder_png,
                job_lock=context.job_lock,
                require_png_header=True,
            )
            generation = storage.promote_staged_page_preview(
                source_document_id=context.source_document_id,
                job_id=context.job_id,
                page_number=page_num,
                expected_sha256=staged.sha256,
                job_lock=context.job_lock,
            )
            promoted.append(
                StagedPageSpec(
                    page_number=page_num,
                    sha256=generation.sha256,
                    size_bytes=generation.size_bytes,
                )
            )
            if context.job_type != IngestionJobType.PREVIEW_REPAIR:
                records.append(
                    DerivedPageRecord(
                        page_number=page_num,
                        extraction_method=ExtractionMethod.PENDING,
                        extracted_text=None,
                        extraction_metadata={
                            "preview_generation": str(context.job_id),
                            "preview_storage_key": generation.storage_key,
                            "preview_sha256": generation.sha256,
                        },
                    )
                )

        return ProcessorExecutionResult(
            target_status=ProcessingStatus.COMPLETED,
            page_count=page_total,
            promoted_pages=tuple(promoted),
            page_records=tuple(records),
            warning_count=0,
            metadata={"processor": "placeholder_c3", "job_type": context.job_type.value},
        )


class MockDocumentProcessor:
    """Offline end-to-end processor using parser and embedding mocks, never a real engine."""

    def __init__(
        self,
        *,
        page_count: int = 3,
        target_words: int = 650,
        overlap_words: int = 80,
        dimensions: int = 384,
    ) -> None:
        if isinstance(page_count, bool) or page_count < 1:
            raise ValueError("page_count must be positive.")
        self._page_count = page_count
        self._target_words = target_words
        self._overlap_words = overlap_words
        self._embedding = MockEmbeddingProvider(dimensions=dimensions)

    def process(
        self,
        context: JobExecutionContext,
        *,
        storage: LocalDocumentStorage,
    ) -> ProcessorExecutionResult:
        context.check_active_or_raise()
        verification = storage.verify_permanent_file(
            context.source_storage_key,
            expected_sha256=context.source_sha256,
        )
        if not verification.exists:
            raise ProcessorExecutionError(
                "Permanent source PDF does not exist before processing.",
                error_code="SOURCE_PDF_MISSING",
                retryable=False,
            )
        if not verification.checksum_matches:
            raise ProcessorExecutionError(
                "Permanent source PDF SHA-256 verification failed.",
                error_code="SOURCE_PDF_CHECKSUM_MISMATCH",
                retryable=False,
            )

        source_path = storage.resolve_permanent_file_path(context.source_storage_key)
        page_count = context.expected_page_count or self._page_count
        if isinstance(page_count, bool) or page_count < 1:
            page_count = self._page_count

        config = ExtractionConfiguration(
            source_document_id=str(context.source_document_id),
            source_document_version_id=None,
            source_page_count_hint=page_count,
        )
        outcome = DocumentExtractionService(
            MockDocumentParserProvider(page_count=page_count)
        ).extract(
            source_path=source_path,
            source_document_id=str(context.source_document_id),
            source_document_version_id=None,
            expected_sha256=context.source_sha256,
            source_page_count=page_count,
            extraction_configuration=config,
        )
        extraction = outcome.extraction
        if outcome.status.value == "failed":
            raise ProcessorExecutionError(
                "Mock document extraction failed completely.",
                error_code="EXTRACTION_FAILED",
                retryable=True,
            )
        reconstructed = reconstruct_document(extraction)
        chunking = chunk_reconstructed_document(
            reconstructed,
            source_document_id=str(context.source_document_id),
            target_words=self._target_words,
            overlap_words=self._overlap_words,
        )

        embedding_vectors: tuple[tuple[float, ...], ...] = ()
        if chunking.chunks:
            batch = self._embedding.embed_documents([chunk.content for chunk in chunking.chunks])
            embedding_vectors = tuple(tuple(vector) for vector in batch.vectors)

        promoted: list[StagedPageSpec] = []
        records: list[DerivedPageRecord] = []
        placeholder_png = build_minimal_valid_png_bytes()
        for page_number in range(1, page_count + 1):
            context.check_active_or_raise()
            staged = storage.stage_page_preview(
                context.job_id,
                page_number,
                placeholder_png,
                job_lock=context.job_lock,
                require_png_header=True,
            )
            generation = storage.promote_staged_page_preview(
                source_document_id=context.source_document_id,
                job_id=context.job_id,
                page_number=page_number,
                expected_sha256=staged.sha256,
                job_lock=context.job_lock,
            )
            promoted.append(
                StagedPageSpec(
                    page_number=page_number,
                    sha256=generation.sha256,
                    size_bytes=generation.size_bytes,
                )
            )
            if context.job_type != IngestionJobType.PREVIEW_REPAIR:
                extracted_page = next(
                    (page for page in extraction.pages if page.page_number == page_number),
                    None,
                )
                page_text = (
                    "\n".join(
                        block.text
                        for block in sorted(
                            extracted_page.content_blocks,
                            key=lambda item: item.reading_order_index,
                        )
                    )
                    if extracted_page is not None
                    else None
                )
                records.append(
                    DerivedPageRecord(
                        page_number=page_number,
                        extraction_method=ExtractionMethod.NATIVE_TEXT,
                        extracted_text=page_text,
                        extraction_metadata={
                            "parser_provider": extraction.parser_provider_name,
                            "parser_version": extraction.parser_provider_version,
                            "page_status": (
                                extracted_page.status.value
                                if extracted_page is not None
                                else "failed"
                            ),
                            "preview_generation": str(context.job_id),
                            "preview_storage_key": generation.storage_key,
                            "preview_sha256": generation.sha256,
                        },
                    )
                )

        status = (
            ProcessingStatus.PARTIAL
            if outcome.status.value == "partial"
            else ProcessingStatus.COMPLETED
        )
        return ProcessorExecutionResult(
            target_status=status,
            page_count=page_count,
            promoted_pages=tuple(promoted),
            page_records=tuple(records),
            warning_count=len(extraction.warnings),
            metadata={
                "processor": "mock_document_c3",
                "job_type": context.job_type.value,
                "parser_provider": extraction.parser_provider_name,
                "parser_version": extraction.parser_provider_version,
                "embedding_provider": self._embedding.provider_id,
                "embedding_model": self._embedding.model_id,
            },
            reconstructed=reconstructed,
            chunking=chunking,
            embedding_vectors=embedding_vectors,
            embedding_model_name=self._embedding.model_id,
        )
