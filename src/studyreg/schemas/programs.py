"""Pydantic schemas for institutions and study program catalog endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InstitutionSummaryResponse(BaseModel):
    """Sanitized public/admin representation of an Institution."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    name: str
    is_active: bool
    corpus_fingerprint: str | None = None
    created_at: datetime
    updated_at: datetime


class InstitutionListResponse(BaseModel):
    """Paginated institution list payload."""

    model_config = ConfigDict(extra="forbid")

    items: list[InstitutionSummaryResponse]
    limit: int
    offset: int


class ProgramSummaryResponse(BaseModel):
    """Sanitized representation of a StudyProgram."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    institution_id: uuid.UUID
    program_code: str
    title: str
    degree_type: str
    faculty: str | None = None
    default_language: str
    corpus_fingerprint: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProgramListResponse(BaseModel):
    """Paginated study-program list payload."""

    model_config = ConfigDict(extra="forbid")

    items: list[ProgramSummaryResponse]
    limit: int
    offset: int


class CreateProgramRequest(BaseModel):
    """Validated payload for creating a new StudyProgram as Platform Administrator."""

    model_config = ConfigDict(extra="forbid")

    institution_id: uuid.UUID
    program_code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    degree_type: str = Field(min_length=1, max_length=100)
    faculty: str | None = Field(default=None, max_length=255)
    default_language: Literal["de", "en"] = "de"
    is_active: bool = True

    @field_validator("program_code", "title", "degree_type")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("faculty")
    @classmethod
    def _strip_optional_faculty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
