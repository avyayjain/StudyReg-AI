"""Pydantic response schemas for program regulation catalog and document status APIs."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class RegulationCatalogItemResponse(BaseModel):
    """Sanitized summary of a currently retrievable regulation visible to the caller."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    regulation_code: str | None
    description: str | None
    applicability_scope: Literal["program_specific", "shared", "institution_wide"]
    created_at: datetime
    updated_at: datetime


class RegulationCatalogResponse(BaseModel):
    """Program-scoped list of regulations available to the Q&A experience."""

    model_config = ConfigDict(extra="forbid")

    study_program_id: uuid.UUID
    as_of_date: date
    total: int
    items: list[RegulationCatalogItemResponse]


class IngestionJobStatusResponse(BaseModel):
    """Safe lifecycle fields for the latest ingestion attempt."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    status: Literal["pending", "processing", "completed", "failed"]
    job_type: Literal["initial_ingestion", "reingestion", "preview_repair"]
    attempt_number: int
    started_at: datetime | None
    completed_at: datetime | None


class DocumentProcessingStatusResponse(BaseModel):
    """Program-authorized, sanitized processing status for one source PDF."""

    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    study_program_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    language: str
    document_type: Literal["original", "translation", "appendix", "supplementary"]
    processing_status: Literal[
        "pending", "processing", "completed", "partial", "degraded", "failed"
    ]
    page_count: int | None
    created_at: datetime
    updated_at: datetime
    latest_job: IngestionJobStatusResponse | None
