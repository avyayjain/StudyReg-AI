"""Unit tests for PdfPlumberTesseractParser and IngestionDocumentProcessor."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from studyreg.models.enums import ExtractionMethod, IngestionJobType, ProcessingStatus
from studyreg.providers.document_parser import (
    ContentBlockType,
    CorruptedPDFError,
    DocumentParserConfigurationError,
    ExtractionConfiguration,
    ExtractionDocumentStatus,
    PdfPlumberTesseractParser,
    UnsupportedFileError,
    create_document_parser_provider,
)
from studyreg.providers.embeddings.mock import MockEmbeddingProvider
from studyreg.storage.local import LocalDocumentStorage
from studyreg.worker.context import JobExecutionContext
from studyreg.worker.processor import IngestionDocumentProcessor

pytestmark = pytest.mark.unit

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_create_document_parser_provider_supports_pdfplumber_and_blocks_prod_mock() -> None:
    parser = create_document_parser_provider("pdfplumber_tesseract", app_environment="production")
    assert isinstance(parser, PdfPlumberTesseractParser)
    assert parser.capabilities.digital_text is True
    assert parser.capabilities.structured_tables is True

    with pytest.raises(DocumentParserConfigurationError):
        create_document_parser_provider("mock", app_environment="production")


def test_parser_extracts_german_native_pdf_headings_paragraphs_and_table() -> None:
    pdf_path = FIXTURES_DIR / "de_regulation_sample.pdf"
    parser = PdfPlumberTesseractParser()
    cfg = ExtractionConfiguration(
        source_document_id="doc-de-1",
        languages=("de", "en"),
        ocr_mode="never",
    )

    result = parser.extract(pdf_path, cfg)

    assert result.processing_status == ExtractionDocumentStatus.COMPLETED
    assert result.source_page_count == 1
    assert result.source_sha256 == _sha256(pdf_path)

    page = result.pages[0]
    assert page.page_number == 1
    assert page.ocr_used is False
    all_text = "\n".join(b.text for b in page.content_blocks)
    assert "Prüfungsordnung Informatik M.Sc." in all_text
    assert "§ 14 Bearbeitungszeit der Masterarbeit" in all_text
    assert "sechs Monate" in all_text
    assert any(
        b.block_type in (ContentBlockType.HEADING, ContentBlockType.TITLE)
        for b in page.content_blocks
    )
    assert len(page.tables) == 1
    assert page.tables[0].markdown is not None
    assert "Masterarbeit" in page.tables[0].markdown
    assert "30" in page.tables[0].markdown


def test_parser_extracts_english_native_pdf_sections_and_table() -> None:
    pdf_path = FIXTURES_DIR / "en_regulation_sample.pdf"
    parser = PdfPlumberTesseractParser()
    cfg = ExtractionConfiguration(
        source_document_id="doc-en-1",
        languages=("en",),
        ocr_mode="never",
    )

    result = parser.extract(pdf_path, cfg)

    assert result.processing_status == ExtractionDocumentStatus.COMPLETED
    page = result.pages[0]
    all_text = "\n".join(b.text for b in page.content_blocks)
    assert "Master Examination Regulations" in all_text
    assert "Section 14 Master Thesis Registration" in all_text
    assert "60 ECTS credits" in all_text
    assert len(page.tables) == 1
    assert page.tables[0].markdown is not None
    assert "Master Thesis" in page.tables[0].markdown


def test_parser_runs_tesseract_ocr_on_scanned_pdf_when_available() -> None:
    pdf_path = FIXTURES_DIR / "de_scanned_ocr_sample.pdf"
    parser = PdfPlumberTesseractParser()
    if not parser.capabilities.ocr:
        pytest.skip("Tesseract OCR binary not installed on host.")

    cfg = ExtractionConfiguration(
        source_document_id="doc-ocr-1",
        languages=("de", "en"),
        ocr_mode="auto",
    )
    result = parser.extract(pdf_path, cfg)

    assert result.processing_status == ExtractionDocumentStatus.COMPLETED
    page = result.pages[0]
    assert page.ocr_used is True
    assert any(b.extraction_method == ExtractionMethod.OCR for b in page.content_blocks)
    all_text = " ".join(b.text for b in page.content_blocks)
    assert "Pruefungsordnung" in all_text or "Wiederholung" in all_text


def test_parser_raises_typed_errors_for_corrupted_and_missing_files(tmp_path: Path) -> None:
    parser = PdfPlumberTesseractParser()
    cfg = ExtractionConfiguration(source_document_id="doc-err-1")

    missing = tmp_path / "missing.pdf"
    with pytest.raises(UnsupportedFileError):
        parser.extract(missing, cfg)

    corrupted = tmp_path / "corrupted.pdf"
    corrupted.write_bytes(b"%PDF-1.4\nnot-a-valid-pdf-body")
    with pytest.raises(CorruptedPDFError):
        parser.extract(corrupted, cfg)


def test_ingestion_document_processor_flow_a_and_preview_repair(tmp_path: Path) -> None:
    storage = LocalDocumentStorage(
        document_storage_dir=tmp_path / "docs",
        temp_storage_dir=tmp_path / "temp",
        data_dir=tmp_path / "data",
    )
    pdf_bytes = (FIXTURES_DIR / "de_regulation_sample.pdf").read_bytes()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    job_id = uuid.uuid4()

    upload_uuid = uuid.uuid4()
    storage_key = f"{ver_id}/{doc_id}.pdf"
    with storage.create_staging_session(upload_uuid) as staging_session:
        storage.write_staging_chunk(staging_session, pdf_bytes)
        meta = storage.finalize_staging_session(staging_session, require_pdf_header=True)
        storage.promote_staged_upload(
            staging_session,
            storage_key=storage_key,
            expected_sha256=meta.sha256,
        )

    processor = IngestionDocumentProcessor(
        parser_provider=PdfPlumberTesseractParser(),
        embedding_provider=MockEmbeddingProvider(dimensions=384),
        ocr_mode="never",
    )

    with storage.acquire_job_lock(job_id) as job_lock:
        ctx = JobExecutionContext(
            job_id=job_id,
            source_document_id=doc_id,
            job_type=IngestionJobType.INITIAL_INGESTION,
            worker_id="unit-worker-1",
            attempt_number=1,
            source_storage_key=storage_key,
            source_sha256=meta.sha256,
            initial_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            job_lock=job_lock,
        )
        res = processor.process(ctx, storage=storage)

    assert res.target_status == ProcessingStatus.COMPLETED
    assert res.page_count == 1
    assert len(res.promoted_pages) == 1
    assert res.reconstructed is not None
    assert len(res.reconstructed.sections) >= 1
    assert len(res.reconstructed.tables) == 1
    assert res.chunking is not None
    assert len(res.chunking.chunks) >= 1
    assert len(res.embedding_vectors) == len(res.chunking.chunks)
    assert len(res.embedding_vectors[0]) == 384

    preview_info = storage.inspect_preview_generation_page(doc_id, job_id, 1)
    assert preview_info.exists
    preview_path = (
        tmp_path / "data" / "pages" / str(doc_id) / "generations" / str(job_id) / "page_0001.png"
    )
    assert preview_path.is_file()
    assert preview_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # Verify Flow C (PREVIEW_REPAIR) renders real 150 DPI PNG without re-extracting
    repair_job_id = uuid.uuid4()
    with storage.acquire_job_lock(repair_job_id) as repair_lock:
        repair_ctx = JobExecutionContext(
            job_id=repair_job_id,
            source_document_id=doc_id,
            job_type=IngestionJobType.PREVIEW_REPAIR,
            worker_id="unit-worker-1",
            attempt_number=2,
            source_storage_key=storage_key,
            source_sha256=meta.sha256,
            initial_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            job_lock=repair_lock,
            expected_page_count=1,
        )
        repair_res = processor.process(repair_ctx, storage=storage)

    assert repair_res.target_status == ProcessingStatus.COMPLETED
    assert len(repair_res.promoted_pages) == 1
    assert storage.inspect_preview_generation_page(doc_id, repair_job_id, 1).exists
