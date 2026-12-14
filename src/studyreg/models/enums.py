"""Controlled vocabularies for regulation document ORM models."""

from __future__ import annotations

from enum import StrEnum


class DocumentLanguage(StrEnum):
    """Initial supported regulation languages (extensible without DB enum locks)."""

    DE = "de"
    EN = "en"


SUPPORTED_LANGUAGES: frozenset[str] = frozenset(lang.value for lang in DocumentLanguage)


class DocumentType(StrEnum):
    """Classification of a source PDF within a regulation version."""

    ORIGINAL = "original"
    TRANSLATION = "translation"
    APPENDIX = "appendix"
    SUPPLEMENTARY = "supplementary"


class ProcessingStatus(StrEnum):
    """Ingestion lifecycle status for a source PDF."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class ExtractionMethod(StrEnum):
    """Extraction strategy recorded per document page."""

    NATIVE_TEXT = "native_text"
    OCR = "ocr"
    MIXED = "mixed"
    PENDING = "pending"


class ChunkElementType(StrEnum):
    """Source element category referenced by a retrieval chunk mapping."""

    PARAGRAPH = "paragraph"
    TABLE = "table"


class IngestionJobStatus(StrEnum):
    """Lifecycle states for an asynchronous document ingestion job."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class IngestionEventType(StrEnum):
    """Structured pipeline stages recorded by append-only ingestion events."""

    FILE_VALIDATION = "file_validation"
    PAGE_EXTRACTION = "page_extraction"
    OCR = "ocr"
    STRUCTURE_EXTRACTION = "structure_extraction"
    CHUNK_GENERATION = "chunk_generation"
    COMPLETED = "completed"
    FAILED = "failed"


class IngestionEventStatus(StrEnum):
    """Outcome state of an individual ingestion pipeline stage event."""

    STARTED = "started"
    SUCCEEDED = "succeeded"
    WARNING = "warning"
    FAILED = "failed"
    SKIPPED = "skipped"
