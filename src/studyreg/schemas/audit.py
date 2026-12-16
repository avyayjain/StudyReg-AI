"""Pydantic response schemas for sanitized security audit log queries."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from studyreg.models import AuditActorType, AuditOutcome


class SecurityAuditLogResponse(BaseModel):
    """Sanitized representation of an append-only SecurityAuditLog record."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    occurred_at: datetime
    actor_type: AuditActorType
    actor_user_id: uuid.UUID | None = None
    actor_identifier: str | None = None
    action: str
    resource_type: str
    resource_id: uuid.UUID | None = None
    institution_id: uuid.UUID | None = None
    study_program_id: uuid.UUID | None = None
    outcome: AuditOutcome
    request_id: str | None = None
    metadata: dict[str, Any]


class SecurityAuditLogListResponse(BaseModel):
    """Paginated response wrapper for security audit log queries."""

    model_config = ConfigDict(extra="forbid")

    items: list[SecurityAuditLogResponse]
    total: int
    limit: int
    offset: int
