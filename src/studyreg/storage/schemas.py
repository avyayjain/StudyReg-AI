"""Typed schemas and constants for StudyReg AI filesystem storage."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

# Matches docs/INGESTION_DESIGN.md 50 MiB upload ceiling.
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
DEFAULT_STREAM_CHUNK_BYTES = 64 * 1024
PDF_MAGIC_HEADER = b"%PDF-"
PNG_MAGIC_HEADER = b"\x89PNG\r\n\x1a\n"
MAX_GENERATION_PAGE_NUMBER = 99999


class PromotionStatus(StrEnum):
    """Outcome classification of promoting a staged PDF into permanent storage."""

    PROMOTED = "promoted"
    DUPLICATE_IDENTICAL = "duplicate_identical"
    CONFLICT_CHECKSUM_MISMATCH = "conflict_checksum_mismatch"


@dataclass(frozen=True, slots=True)
class StagingWriteResult:
    """Progress returned after streaming a chunk into temporary upload staging."""

    upload_id: uuid.UUID
    bytes_written: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class StagedUploadMetadata:
    """Metadata summarizing a temporary staged upload payload."""

    upload_id: uuid.UUID
    size_bytes: int
    sha256: str
    finalized: bool
    has_pdf_header: bool
    payload_exists: bool


@dataclass(frozen=True, slots=True)
class PromotionResult:
    """Typed outcome of promoting a staged upload into permanent storage."""

    upload_id: uuid.UUID
    storage_key: str
    status: PromotionStatus
    created: bool
    sha256: str
    existing_sha256: str | None
    size_bytes: int


@dataclass(frozen=True, slots=True)
class PermanentVerificationResult:
    """Result of checking a permanent document file against an expected SHA-256."""

    storage_key: str
    exists: bool
    expected_sha256: str
    actual_sha256: str | None
    checksum_matches: bool
    size_bytes: int | None


@dataclass(frozen=True, slots=True)
class StagedPreviewResult:
    """Result of staging a rendered 150 DPI page preview inside job scratch."""

    job_id: uuid.UUID
    page_number: int
    staged_relative_key: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class GenerationPageResult:
    """Result of promoting a page preview into an immutable job generation."""

    source_document_id: uuid.UUID
    job_id: uuid.UUID
    page_number: int
    storage_key: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class PreviewPageInspection:
    """Result of verifying existence, PNG magic header, and optional SHA-256 of a preview."""

    storage_key: str
    exists: bool
    is_valid_png: bool
    expected_sha256: str | None
    actual_sha256: str | None
    checksum_matches: bool | None
    size_bytes: int | None
