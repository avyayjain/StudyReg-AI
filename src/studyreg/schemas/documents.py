"""Pydantic response schemas for protected document upload endpoints."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field


class DocumentUploadResponse(BaseModel):
    """Sanitized 202 Accepted payload returned after safe upload and registration."""

    document_id: uuid.UUID
    ingestion_job_id: uuid.UUID
    sha256_checksum: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    processing_status: Literal["pending"] = "pending"
