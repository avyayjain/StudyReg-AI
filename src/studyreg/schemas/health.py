"""Pydantic response schemas for application liveness and readiness endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LivenessResponse(BaseModel):
    """Lightweight liveness check payload (no database dependencies)."""

    status: Literal["ok"] = "ok"
    app_name: str
    environment: str


class ReadinessResponse(BaseModel):
    """Sanitized public database readiness payload mirroring `to_public_dict()`."""

    model_config = ConfigDict(populate_by_name=True)

    status: Literal["healthy", "unhealthy", "mismatch"]
    database: str | None = None
    schema_name: str | None = Field(default=None, alias="schema")
    vector_extension_version: str | None = None
    embedding_dimension: int | None = None
    error_code: str | None = None
