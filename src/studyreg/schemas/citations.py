"""Pydantic response schemas for protected visual citation inspection."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field


class CitationBoundingBoxResponse(BaseModel):
    """PDF-point bounding box anchored to a 1-based page."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_number: int = Field(ge=1)
    x0: float
    y0: float
    x1: float
    y1: float
    coordinate_system: str = "pdf_points_top_left"
    element_type: str = "paragraph"
    element_id: str | None = None


class CitationPageDimensionResponse(BaseModel):
    """Original PDF page dimensions and rotation for accurate UI scaling."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_number: int = Field(ge=1)
    width_points: float | None = None
    height_points: float | None = None
    rotation_degrees: int = 0


class CitationDetailResponse(BaseModel):
    """Authorized citation provenance, visual coordinates, and safe preview link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_id: uuid.UUID
    study_program_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_title: str
    regulation_code: str | None = None
    regulation_version_id: uuid.UUID
    version_label: str
    source_document_id: uuid.UUID
    page_start: int = Field(ge=1)
    page_end: int = Field(ge=1)
    section_id: uuid.UUID | None = None
    section_path: str | None = None
    cited_text: str
    language: str
    coordinate_system: str = "pdf_points_top_left"
    bounding_boxes: list[CitationBoundingBoxResponse] = Field(default_factory=list)
    page_dimensions: list[CitationPageDimensionResponse] = Field(default_factory=list)
    preview_available: bool = False
    preview_url: str | None = None
